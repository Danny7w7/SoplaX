import logging
from pathlib import PurePosixPath
from urllib.parse import urlencode

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.views import PasswordResetConfirmView
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.core.paginator import InvalidPage, Paginator
from django.db import DatabaseError, IntegrityError, router, transaction
from django.db.models import Count, Exists, OuterRef, Prefetch, Q, Sum
from django.http import FileResponse, Http404, HttpResponsePermanentRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import get_language, gettext as _, ngettext
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_safe
from django_ratelimit.core import is_ratelimited
from redis.exceptions import RedisError


from . import search
from .account_mail import queue_account_email, send_password_reset_email, send_registration_email, token_digest
from .forms import AccountEmailForm, AccountSetPasswordForm, RegistrationForm
from .members import actor_follow_context, video_member_context
from .middleware import auth_service_unavailable
from .models import (
    Actor, Categoria, DerechosVideo, EstadoRevision, RecursoMetadato, RegistroPendiente, ReproduccionesDiarias, Usuario,
    Videos,
)
from .play_ads import AdLayout, get_home_ad_layout, get_play_ad_layout, home_feed_desktop_cards
from .pause_ad import pause_ad_enabled
from .preroll import preroll_enabled
from .popunder import popunder_configuration
from .recommendations import continue_watching_entries, for_you_videos, personalized_play_recommendations
from .reproducciones import con_reproducciones, ordenar_catalogo_inicio, token_reproduccion
from .sfw import is_member
from .verticales import con_orientacion, marcar_vertical, primer_video_horizontal
from .video_previews import queue_video_preview
from .video_markers import editor_marcadores, guardar_marcadores
from .seo import indexacion
from .seo.metadata import SEOContext, resolve as resolve_seo
from .seo.rules import PageType, summarize_meta_description
from .seo.structured_data import actor_structured_data, home_structured_data, video_structured_data
from .video_slider import video_slider_configuration
from .video_uploads import (
    VideoManagementForm, VideoUploadForm, guardar_video_cargado, iniciar_revision_derechos, store_video_uploads, thumbnail_webp_content,
    upload_error_response, upload_success_response, wants_upload_json,
)


logger = logging.getLogger(__name__)
REGISTRATION_SESSION_KEY = "_registration_token_hash"
CATALOG_PAGE_SIZE = 24
# Most columns .video-grid reaches inside the container (cards.css, tokens.css).
CATALOG_GRID_COLUMNS = 4


def home_page_size(request):
    """Add videos until the feed ad cards and videos fill the last desktop row."""
    cards = home_feed_desktop_cards(request=request)
    return CATALOG_PAGE_SIZE + (-(CATALOG_PAGE_SIZE + cards) % CATALOG_GRID_COLUMNS)


@require_http_methods(["GET", "HEAD", "POST"])
def legacy_home(request):
    if request.method == "POST":
        return index(request)
    return HttpResponsePermanentRedirect(reverse("home", query=request.GET))


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def legacy_account(request, destination, **kwargs):
    target = reverse(destination, kwargs=kwargs, query=request.GET)
    return redirect(target, preserve_request=request.method == "POST")


def _catalog_url(page_number=1, query="", params=None):
    """URL del catálogo; «params» conserva los filtros y el orden de una búsqueda."""
    values = {}
    if query:
        values["search"] = query
    values.update({key: value for key, value in (params or {}).items() if value})
    if page_number != 1:
        values["page"] = page_number
    path = reverse("home")
    return f"{path}?{urlencode(values)}" if values else path


def _search_context(request, query, result, page):
    """Filtros, facetas, correcciones y entidad destacada de una página de resultados."""
    filters = result.filtros
    params = {**filters.parametros(), "sort": result.orden if result.orden != search.orden_valido("", con_texto=bool(result.efectiva)) else ""}
    sort_options = [
        (value, label) for value, label in (
            ("relevance", _("Relevance")), ("newest", _("Newest")),
            ("popular", _("Most viewed")), ("longest", _("Longest")),
        )
        if value != "relevance" or result.efectiva
    ]
    duration_options = [("short", _("Under 10 min")), ("medium", _("10–20 min")), ("long", _("Over 20 min"))]
    selected = search.etiquetas_filtros(filters)
    selected_labels = {
        "studio": _("Studio"), "performer": _("Performer"), "category": _("Category"), "duration": _("Duration"),
    }
    if filters.duration:
        selected["duration"] = dict(duration_options)[filters.duration]
    active_filters = [
        {
            "label": selected_labels[key], "value": value,
            "remove_url": _catalog_url(query=query, params={k: v for k, v in params.items() if k != key}),
        }
        for key, value in selected.items()
    ]
    entity = None
    if page.number == 1 and result.efectiva and not filters:
        entity = search.entidad_destacada(result.efectiva, result.huella)
        if entity:
            entity["image"] = search.imagenes_entidades([entity], sfw=request.sfw_active).get((entity["tipo"], entity["id"]), "")
    corrected = result.corregida.original if result.corregida else ""
    suggested = result.sugerida.original if result.sugerida else ""
    popular = {}
    if not page.object_list:
        catalog = search.entidades(result.huella)
        popular = {
            "performers": [search.con_url("performer", item) for item in catalog["actores"][:8]],
            "categories": [search.con_url("category", item) for item in catalog["categorias"][:8]],
        }
    return {
        "search_params": params,
        "search_facets": search.facetas(result, selected),
        "search_selected": {key: str(value) for key, value in filters.parametros().items()},
        "search_sort": result.orden,
        "sort_options": sort_options,
        "duration_options": duration_options,
        "active_filters": active_filters,
        "clear_filters_url": _catalog_url(query=query) if len(active_filters) > 1 else "",
        "search_entity": entity,
        "search_corrected": corrected,
        "search_corrected_url": _catalog_url(query=corrected) if corrected else "",
        "search_suggested": suggested,
        "search_suggested_url": _catalog_url(query=suggested, params=params) if suggested else "",
        "search_approximate": result.aproximada,
        "search_popular": popular,
    }


HOME_HUB_LINKS_SECONDS = 600
HOME_CACHE_ERRORS = (RedisError, OSError, ValueError)


def home_hub_links(limit=12):
    """Categorías y actores indexables con más videos públicos, para enlazar desde la portada.

    Se guarda 10 minutos por idioma: la portada es la página más visitada y la VPS tiene 1 núcleo."""
    key = f"home:hub-links:v1:{get_language()}:{limit}"
    try:
        cached = cache.get(key)
    except HOME_CACHE_ERRORS:  # sin caché disponible, se calcula en el momento
        cached = None
    if cached is not None:
        return cached
    links = _home_hub_links(limit)
    try:
        cache.set(key, links, HOME_HUB_LINKS_SECONDS)
    except HOME_CACHE_ERRORS:
        pass
    return links


def _home_hub_links(limit):
    from .hubs import public_videos_relation_filter

    relation = public_videos_relation_filter()
    categories = indexacion.filtrar_indexables(Categoria.objects.all(), "descripcion", relation).order_by("-video_count", "nombre")
    performers = indexacion.filtrar_indexables(
        Actor.objects.filter(estado=EstadoRevision.APROBADO), "biografia", relation,
    ).order_by("-video_count", "nombre")
    return (
        [(item.nombre_local, item.get_absolute_url()) for item in categories[:limit]],
        [(item.nombre, item.get_absolute_url()) for item in performers[:limit]],
    )


@require_http_methods(["GET", "HEAD", "POST"])
def index(request):
    if request.method == "POST":
        query = request.POST.get("search", "").strip()[:100]
        return redirect(_catalog_url(query=query))
    query = request.GET.get("search", "").strip()[:100]
    filters = search.Filtros.desde(request.GET)
    searching = bool(query or filters)
    result = None
    if searching:
        result = search.buscar(query, filters, request.GET.get("sort", ""))
        results = result.videos
    else:
        results = con_orientacion(ordenar_catalogo_inicio(con_reproducciones(Videos.objects.publicos())))

    try:
        page_size = CATALOG_PAGE_SIZE if searching else home_page_size(request)
        page = Paginator(results, page_size).page(request.GET.get("page", 1))
    except InvalidPage as exc:
        raise Http404(_("This catalog page does not exist.")) from exc

    videos = page.object_list
    # Vertical videos stay in the grid but never fill the 16:9 featured poster.
    featured = primer_video_horizontal(videos) if not searching and page.number == 1 else None
    # Sign once so the head preload, poster, backdrop and card reuse one download.
    featured_thumbnail = featured.miniatura.url if featured and featured.miniatura else ""
    ads = AdLayout() if searching else get_home_ad_layout(len(videos), request=request)
    request.ad_frame_origins = ads.origins
    popunder = popunder_configuration(request, has_videos=bool(videos), search=searching)
    request.popunder_enabled = bool(popunder)
    video_slider = video_slider_configuration(request, has_videos=bool(videos), search=searching)
    request.video_slider_enabled = bool(video_slider)
    canonical_url = "" if searching else f"{settings.PUBLIC_BASE_URL}{_catalog_url(page.number)}"
    seo = resolve_seo(SEOContext(
        PageType.CATALOG if searching else PageType.PAGINATED if page.number > 1 else PageType.HOME,
        # Search terms can contain private input. They are not SEO variables.
        title=_("Search results") if searching else (_("Catalog · Page %(page)s") % {"page": page.number} if page.number > 1 else ""),
        page_name=_("Catalog"), page_number=page.number, canonical=canonical_url, public_url=canonical_url,
        robots="noindex, follow" if searching else "", page_key="home" if not searching and page.number == 1 else "",
        language=request.LANGUAGE_CODE,
    ))
    params = {}
    context = {}
    if searching:
        context = _search_context(request, query, result, page)
        params = context["search_params"]
    continue_watching = ()
    for_you_preview = ()
    top_categories, top_performers = home_hub_links() if not searching and page.number == 1 else ([], [])
    if not searching and page.number == 1 and is_member(request):
        continue_watching = continue_watching_entries(request.user, limit=4)
        exclude_for_you = {entry.video_id for entry in continue_watching}
        if featured is not None:
            exclude_for_you.add(featured.pk)
        for_you_qs, signals = for_you_videos(request.user, exclude_ids=exclude_for_you, limit=4)
        if signals.has_signals:
            for_you_preview = list(for_you_qs)
    return render(
        request,
        "index.html",
        {
            "videos": videos,
            "featured": featured,
            "featured_thumbnail": featured_thumbnail,
            "continue_watching": continue_watching,
            "for_you_preview": for_you_preview,
            "top_categories": top_categories,
            "top_performers": top_performers,
            "page": page,
            "query": query,
            "searching": searching,
            "canonical_url": canonical_url,
            "seo": seo,
            "structured_data": home_structured_data(seo, language=request.LANGUAGE_CODE) if not searching and page.number == 1 else (),
            "previous_page_url": _catalog_url(page.previous_page_number(), query, params) if page.has_previous() else "",
            "next_page_url": _catalog_url(page.next_page_number(), query, params) if page.has_next() else "",
            "ads": ads,
            "popunder": popunder,
            "video_slider": video_slider,
            **context,
        },
    )


@require_safe
def search_suggest(request):
    """Sugerencias del buscador de la cabecera, en JSON."""
    query = request.GET.get("q", "").strip()[:100]
    payload = {"query": query, "searchUrl": _catalog_url(query=query) if query else ""}
    if len(query) >= 2:
        try:
            limited = is_ratelimited(request, group="search_suggest", key="ip", rate="120/m", increment=True)
        except RedisError:
            return JsonResponse({"error": "unavailable"}, status=503, headers={"Cache-Control": "no-store"})
        if limited:
            return JsonResponse({"error": "rate_limited"}, status=429, headers={"Cache-Control": "no-store"})
    payload.update(search.sugerencias(query, sfw=request.sfw_active, idioma=request.LANGUAGE_CODE))
    response = JsonResponse(payload)
    response["Cache-Control"] = "private, max-age=60"
    response["X-Robots-Tag"] = "noindex, nofollow"
    patch_vary_headers(response, ("Cookie", "Accept-Language"))
    return response


def video_permission(action):
    def check_permission(user):
        if not user.is_active or not user.is_staff:
            raise PermissionDenied
        if user.is_superuser:
            return True
        if action == "view":
            allowed = user.has_perm("app.view_videos") or user.has_perm("app.change_videos")
        else:
            allowed = user.has_perm(f"app.{action}_videos")
        if not allowed:
            raise PermissionDenied
        return True

    return user_passes_test(check_permission)


def can_view_video_manager(user):
    return user.is_active and user.is_staff and (
        user.is_superuser or user.has_perm("app.view_videos") or user.has_perm("app.change_videos")
    )


def video_assets(video):
    assets = []
    for field_name in ("video", "miniatura", "preview"):
        asset = getattr(video, field_name)
        if asset and asset.name:
            assets.append((asset.storage, asset.name))
    return assets


def delete_unreferenced_video_assets(assets, *, using=None):
    failed = []
    deleted = set()
    using = using or router.db_for_write(Videos)
    for storage, name in assets:
        identity = (id(storage), name)
        if not name or identity in deleted:
            continue
        deleted.add(identity)
        try:
            still_referenced = Videos.objects.using(using).filter(
                Q(video=name) | Q(miniatura=name) | Q(preview=name)
            ).exists()
        except DatabaseError:
            logger.exception("No se pudo comprobar si el archivo sigue vinculado: %s", name)
            failed.append(name)
            continue
        if still_referenced:
            continue
        try:
            storage.delete(name)
        except Exception:
            logger.exception("No se pudo eliminar el archivo asociado al video: %s", name)
            failed.append(name)
    return failed


@require_GET
@login_required
@video_permission("view")
def video_manager(request):
    query = request.GET.get("q", "").strip()[:100]
    active_filter = request.GET.get("filtro", "todos")
    video_filters = (
        ("todos", "Todos"),
        ("publicados", "Publicados"),
        ("pendientes", "Fuera del catálogo"),
        ("sin_categoria", "Sin categoría"),
    )
    if active_filter not in {key for key, _ in video_filters}:
        active_filter = "todos"
    base = Videos.objects.select_related("idioma", "estudio").prefetch_related("categorias").order_by("-pk")
    videos = con_reproducciones(base.annotate(
        es_publico=Exists(Videos.objects.publicos().exclude(video="").filter(pk=OuterRef("pk"))),
        total_categorias=Count("categorias", distinct=True),
    ))
    if active_filter == "publicados":
        videos = videos.filter(es_publico=True)
    elif active_filter == "pendientes":
        videos = videos.filter(es_publico=False)
    elif active_filter == "sin_categoria":
        videos = videos.filter(total_categorias=0)
    if query:
        videos = videos.filter(
            Q(nombre__icontains=query)
            | Q(descripcion__icontains=query)
            | Q(categorias__nombre__icontains=query)
            | Q(actores__nombre__icontains=query)
            | Q(idioma__nombre__icontains=query)
            | Q(estudio__nombre__icontains=query)
            | Q(posturas__nombre__icontains=query)
        ).distinct()

    page = Paginator(videos, 20).get_page(request.GET.get("page"))
    totals = Videos.objects.aggregate(total=Count("pk"), visits=Sum("visitas"))
    can_review_rights = (
        request.user.is_superuser
        or request.user.has_perm("app.view_derechosvideo")
        or request.user.has_perm("app.change_derechosvideo")
        or request.user.has_perm("app.add_derechosvideo")
    )
    return render(
        request,
        "video_manager_list.html",
        {
            "videos": page.object_list,
            "page": page,
            "query": query,
            "filters": video_filters,
            "active_filter": active_filter,
            "total_videos": totals["total"],
            "total_aperturas": totals["visits"] or 0,
            "total_reproducciones": ReproduccionesDiarias.objects.aggregate(total=Sum("total"))["total"] or 0,
            "can_add": request.user.is_superuser or request.user.has_perm("app.add_videos"),
            "can_change": request.user.is_superuser or request.user.has_perm("app.change_videos"),
            "can_delete": request.user.is_superuser or request.user.has_perm("app.delete_videos"),
            "can_review_rights": can_review_rights,
        },
    )


@require_http_methods(["GET", "HEAD", "POST"])
@login_required
@video_permission("add")
def video_manager_add(request):
    form = VideoUploadForm(request.POST or None, request.FILES or None)
    valid = request.method == "POST" and form.is_valid()
    markers = editor_marcadores(request, form.instance)
    if valid and (markers is None or not markers.is_bound or markers.is_valid()):
        video = form.save(commit=False)
        using = router.db_for_write(Videos)
        try:
            with store_video_uploads(video), transaction.atomic(using=using):
                guardar_video_cargado(form, markers, using=using)
        except (DatabaseError, OSError, BotoCoreError, ClientError):
            logger.exception("No se pudo crear un video desde el panel propio.")
            form.add_error(None, "No se pudo guardar el video. Vuelve a seleccionar los archivos.")
        else:
            messages.success(request, f"Se agregó «{video.nombre}» a la biblioteca.")
            response = redirect("video_manager" if can_view_video_manager(request.user) else "video_manager_add")
            return upload_success_response(response.url) if wants_upload_json(request) else response

    if request.method == "POST" and wants_upload_json(request):
        return upload_error_response(form, markers=markers)

    return render(
        request,
        "video_manager_form.html",
        {
            "form": form,
            "markers": markers,
            "managed_video": None,
            "is_editing": False,
            "can_view_videos": can_view_video_manager(request.user),
        },
    )


@require_http_methods(["GET", "HEAD", "POST"])
@login_required
@video_permission("change")
def video_manager_edit(request, video_id):
    using = router.db_for_write(Videos)
    video = get_object_or_404(Videos.objects.using(using), pk=video_id)
    from .models import SEOOverride
    from .seo.forms import OverrideForm
    from .seo.operations import save_record
    can_edit_seo = request.user.has_perm("app.view_seo") and request.user.has_perm("app.personalize_seo")
    seo_submitted = request.method == "POST" and any(key.startswith("seo-") for key in request.POST)
    if seo_submitted and not can_edit_seo:
        raise PermissionDenied
    seo_form = None
    if can_edit_seo:
        override = SEOOverride.objects.filter(video=video).first() or SEOOverride(video=video)
        seo_form = OverrideForm(request.POST if seo_submitted else None, instance=override, prefix="seo")
    current_assets = {
        field_name: (getattr(video, field_name).storage, getattr(video, field_name).name)
        for field_name in ("video", "miniatura")
        if getattr(video, field_name) and getattr(video, field_name).name
    }
    current_preview = (video.preview.storage, video.preview.name) if video.preview else None
    original_premium = video.es_premium
    form = VideoManagementForm(request.POST or None, request.FILES or None, instance=video)
    valid = request.method == "POST" and form.is_valid()
    markers = editor_marcadores(request, form.instance)
    if valid and (markers is None or not markers.is_bound or markers.is_valid()) and (not seo_submitted or seo_form.is_valid()):
        uploaded_fields = list(
            field_name
            for field_name in ("video", "miniatura")
            if form.files.get(form.add_prefix(field_name))
        )
        thumbnail_related = "miniatura" in uploaded_fields or (
            form.cleaned_data["es_premium"] != original_premium and "miniatura" in current_assets
        )
        old_assets = [current_assets[field_name] for field_name in uploaded_fields if field_name in current_assets]
        if "video" in uploaded_fields and current_preview:
            old_assets.append(current_preview)
        try:
            video = form.save(commit=False)
            if video.es_premium != original_premium and "miniatura" not in uploaded_fields and "miniatura" in current_assets:
                storage, old_name = current_assets["miniatura"]
                with storage.open(old_name, "rb") as thumbnail:
                    webp = thumbnail_webp_content(thumbnail.read())
                replacement = ContentFile(webp, name="miniatura.webp")
                replacement.content_type = "image/webp"
                video.miniatura = replacement
                uploaded_fields.append("miniatura")
                old_assets.append(current_assets["miniatura"])
            with store_video_uploads(video, fields=uploaded_fields):
                with transaction.atomic(using=using):
                    video.save(using=using, update_fields=form.video_update_fields() | set(uploaded_fields))
                    form.save_m2m()
                    guardar_marcadores(markers, video)
                    if seo_submitted:
                        save_record(seo_form.instance, seo_form.cleaned_data, actor=request.user,
                                    expected_revision=seo_form.cleaned_data["revision"], source="video-editor")
                    if "video" in uploaded_fields:
                        if form.video_vertical:
                            marcar_vertical(video, using=using)
                        iniciar_revision_derechos(video, using=using)
                        queue_video_preview(video, using=using)
        except ValidationError as error:
            form.add_error(None, " ".join(error.messages))
        except (DatabaseError, OSError, BotoCoreError, ClientError, ValueError):
            logger.exception("No se pudo actualizar el video %s desde el panel propio.", video_id)
            form.add_error(
                "miniatura" if thumbnail_related else None,
                "No se pudo guardar el video. Vuelve a seleccionar los archivos.",
            )
        else:
            failed = delete_unreferenced_video_assets(old_assets, using=using)
            if failed:
                messages.warning(
                    request,
                    "El video se guardó, pero no se pudieron retirar todos los archivos reemplazados de S3.",
                )
            else:
                messages.success(request, f"Se guardaron los cambios de «{video.nombre}».")
            response = redirect("video_manager")
            return upload_success_response(response.url) if wants_upload_json(request) else response

    if request.method == "POST" and wants_upload_json(request):
        return upload_error_response(form, additional_forms=(seo_form,) if seo_submitted else (), markers=markers)

    managed_video = get_object_or_404(Videos.objects.using(using), pk=video_id)
    rights = DerechosVideo.objects.using(using).filter(video_id=video_id).first()
    rights_url = ""
    if rights and (request.user.is_superuser or request.user.has_perm("app.view_derechosvideo") or request.user.has_perm("app.change_derechosvideo")):
        rights_url = reverse("studio_rights_edit", args=[video_id])
    elif not rights and (request.user.is_superuser or request.user.has_perm("app.add_derechosvideo")):
        rights_url = reverse("studio_rights_edit", args=[video_id])
    return render(
        request,
        "video_manager_form.html",
        {
            "form": form,
            "markers": markers,
            "managed_video": managed_video,
            "es_publico": Videos.objects.using(using).publicos().exclude(video="").filter(pk=video_id).exists(),
            "rights_url": rights_url,
            "is_editing": True,
            "seo_form": seo_form,
            "can_view_videos": can_view_video_manager(request.user),
        },
    )


@never_cache
@require_safe
@login_required
@video_permission("change")
def video_manager_thumbnail_download(request, video_id):
    using = router.db_for_write(Videos)
    video = get_object_or_404(Videos.objects.using(using), pk=video_id)
    if not video.miniatura:
        raise Http404("Este video no tiene miniatura.")
    try:
        thumbnail = video.miniatura.open("rb")
    except (BotoCoreError, ClientError, OSError):
        logger.exception("No se pudo abrir la miniatura del video %s.", video_id)
        raise Http404("La miniatura no está disponible.")
    return FileResponse(
        thumbnail,
        as_attachment=True,
        filename=PurePosixPath(video.miniatura.name).name,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@login_required
@video_permission("delete")
def video_manager_delete(request, video_id):
    using = router.db_for_write(Videos)
    video = get_object_or_404(Videos.objects.using(using), pk=video_id)
    if request.method == "POST":
        title = video.nombre
        assets = video_assets(video)
        try:
            with transaction.atomic(using=using):
                video.delete(using=using)
        except DatabaseError:
            logger.exception("No se pudo eliminar el video %s desde el panel propio.", video_id)
            messages.error(request, "No se pudo eliminar el video. Inténtalo de nuevo.")
        else:
            failed = delete_unreferenced_video_assets(assets, using=using)
            if failed:
                messages.warning(
                    request,
                    f"Se eliminó «{title}», pero no se pudieron retirar todos sus archivos de S3.",
                )
            else:
                messages.success(request, f"Se eliminó «{title}» y sus archivos asociados.")
        return redirect("video_manager" if can_view_video_manager(request.user) else "admin:index")

    return render(
        request,
        "video_manager_delete.html",
        {"managed_video": video, "can_view_videos": can_view_video_manager(request.user)},
    )


def safe_next_url(request, raw):
    candidate = (raw or "").strip()
    if not candidate or len(candidate) > 300 or not candidate.startswith("/") or candidate.startswith("//"):
        return ""
    if not url_has_allowed_host_and_scheme(
        candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return ""
    return candidate


def account_email_request(request, *, task, title, instruction, show_benefits=False, preserve_next=False):
    raw_next = request.POST.get("next", "") if request.method == "POST" else request.GET.get("next", "")
    next_url = safe_next_url(request, raw_next) if preserve_next else ""
    form = AccountEmailForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        email = form.cleaned_data["email"]
        try:
            limited = is_ratelimited(
                request,
                group=task.__name__,
                key=lambda group, request: email,
                rate="3/h",
                method="POST",
                increment=True,
            )
            if not limited:
                extra = {"next_url": next_url} if next_url else {}
                queue_account_email(task, email, **extra)
        except RedisError:
            logger.warning("El servicio de cuentas no pudo conectar con Redis.")
            return auth_service_unavailable()
        return redirect("account_email_sent")
    return render(
        request,
        "account_email.html",
        {
            "form": form,
            "title": title,
            "instruction": instruction,
            "show_benefits": show_benefits,
            "next_url": next_url,
        },
    )


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def register(request):
    return account_email_request(
        request,
        task=send_registration_email,
        title=_("Create an account"),
        instruction=_("Enter your email address. We'll send you a link to complete your free account."),
        show_benefits=True,
        preserve_next=True,
    )


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def recover_password(request):
    return account_email_request(
        request,
        task=send_password_reset_email,
        title=_("Reset your password"),
        instruction=_("Enter the email address associated with your account."),
    )


@never_cache
@require_safe
def account_email_sent(request):
    return render(request, "account_email_sent.html")


def valid_registrations():
    return RegistroPendiente.objects.filter(expires_at__gt=timezone.now())


@never_cache
@require_GET
def register_token(request, token):
    digest = token_digest(token)
    if valid_registrations().filter(pk=digest).exists():
        request.session[REGISTRATION_SESSION_KEY] = digest
    else:
        request.session.pop(REGISTRATION_SESSION_KEY, None)
    return redirect("register_confirm")


@sensitive_post_parameters()
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def register_confirm(request):
    digest = request.session.get(REGISTRATION_SESSION_KEY)
    registration = valid_registrations().filter(pk=digest).first()
    if registration is None:
        return render(request, "register_confirm.html")

    form = RegistrationForm(
        request.POST if request.method == "POST" else None, email=registration.email
    )
    if form.is_valid():
        destination = ""
        try:
            with transaction.atomic():
                registration = valid_registrations().select_for_update().filter(pk=digest).first()
                if registration is None or Usuario.objects.filter(email=registration.email).exists():
                    return render(request, "register_confirm.html")
                destination = safe_next_url(request, registration.next_url)
                user = form.save()
                registration.delete()
        except IntegrityError:
            # The unique email constraint resolves simultaneous confirmations of different links.
            if Usuario.objects.filter(email=form.instance.email).exists():
                return render(request, "register_confirm.html")
            raise
        request.session.pop(REGISTRATION_SESSION_KEY, None)
        login(request, user)
        return redirect(destination or reverse("home"))
    return render(request, "register_confirm.html", {"form": form})


class AccountPasswordResetConfirmView(PasswordResetConfirmView):
    form_class = AccountSetPasswordForm
    template_name = "password_reset_confirm.html"
    success_url = reverse_lazy("password_reset_complete")
    http_method_names = ["get", "head", "post", "options"]

    def dispatch(self, request, *args, **kwargs):
        if request.method == "POST":
            with transaction.atomic():
                return super().dispatch(request, *args, **kwargs)
        return super().dispatch(request, *args, **kwargs)

    def get_user(self, uidb64):
        user = super().get_user(uidb64)
        if user is not None and self.request.method == "POST":
            # Check the reset token against the current password under the same lock as the save.
            user = Usuario.objects.select_for_update().filter(pk=user.pk).first()
        if user is not None and user.is_active and user.has_usable_password():
            return user
        return None


def video_recommendations(video, user=None):
    return personalized_play_recommendations(video, user)


def video_fallback_description(video):
    title = " ".join((video.titulo or "").split()) or "SoplaX"
    performers = [actor.nombre for actor in video.actores.all() if actor.nombre][:3]
    studio = video.estudio.nombre if video.estudio_id and video.estudio.estado == EstadoRevision.APROBADO else ""
    categories = [cat.nombre_local for cat in video.categorias.all() if cat.nombre][:3]

    if performers and studio:
        summary = _("Watch %(title)s starring %(performers)s from %(studio)s completely free in HD on SoplaX.") % {
            "title": title,
            "performers": ", ".join(performers),
            "studio": studio,
        }
    elif performers:
        summary = _("Watch %(title)s starring %(performers)s completely free in HD on SoplaX.") % {
            "title": title,
            "performers": ", ".join(performers),
        }
    elif studio:
        summary = _("Watch %(title)s from %(studio)s completely free in HD on SoplaX.") % {
            "title": title,
            "studio": studio,
        }
    else:
        summary = _("Watch %(title)s completely free in HD on SoplaX.") % {"title": title}

    if categories:
        summary = f"{summary} " + _("Full scene in %(categories)s.") % {"categories": ", ".join(categories)}
    return summary


def main_categories(video, limit=3):
    """Las categorías indexables del video con más videos públicos: las únicas que se enlazan desde /watch/."""
    from .hubs import public_videos_relation_filter

    ids = [item.pk for item in video.categorias.all()]
    if not ids:
        return []
    return list(
        indexacion.filtrar_indexables(
            Categoria.objects.filter(pk__in=ids), "descripcion", public_videos_relation_filter(),
        ).order_by("-video_count", "nombre")[:limit]
    )


@require_safe
def play_(request, id, slug=None):
    cast = Actor.objects.exclude(estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO))
    videos = Videos.objects.publicos().exclude(video="").select_related("seo_override", "estudio__red").prefetch_related(
        Prefetch("actores", queryset=cast),
        "categorias",
    )
    video = get_object_or_404(con_reproducciones(videos), pk=id)
    canonical_path = video.get_absolute_url()
    if slug is None or request.path != canonical_path:
        query = request.GET.urlencode()
        target = f"{canonical_path}?{query}" if query else canonical_path
        return HttpResponsePermanentRedirect(target)

    recommended_videos = video_recommendations(video, user=request.user)
    member_state = video_member_context(request, video)
    ads = get_play_ad_layout(len(recommended_videos), request=request)
    request.ad_frame_origins = ads.origins
    request.preroll_enabled = preroll_enabled(request)
    request.pause_ad_enabled = pause_ad_enabled(request)
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    video_summary = "" if (video.texto or "").strip() else video_fallback_description(video)
    meta_description = summarize_meta_description(video.texto) if (video.texto or "").strip() else video_summary
    seo = resolve_seo(
        SEOContext(
            PageType.VIDEO, video.titulo, meta_description, video.titulo,
            canonical=canonical_url, public_url=canonical_url,
            language=request.LANGUAGE_CODE, og_type="video.other",
        ),
        video=video,
    )
    principales = main_categories(video)
    first_category = principales[0] if principales else None
    watch_breadcrumbs = [(_("Home"), reverse("home"))]
    if first_category is not None:
        watch_breadcrumbs.append((_("Categories"), reverse("categories_index")))
        watch_breadcrumbs.append((first_category.nombre_local, first_category.get_absolute_url()))
    watch_breadcrumbs.append((video.titulo, canonical_path))
    return render(
        request,
        "play.html",
        {
            "video": video,
            "video_summary": video_summary,
            "canonical_url": canonical_url,
            "seo": seo,
            "structured_data": video_structured_data(
                video, seo, canonical_url=canonical_url, language=request.LANGUAGE_CODE, main_category=first_category,
            ),
            "breadcrumbs": watch_breadcrumbs,
            "main_category_ids": [item.pk for item in principales],
            # Las principales primero; el resto conserva su orden.
            "video_categories": principales + [item for item in video.categorias.all() if item not in principales],
            "recommended_videos": recommended_videos,
            "member_state": member_state,
            "ads": ads,
            "preroll_enabled": request.preroll_enabled,
            "pause_ad_enabled": request.pause_ad_enabled,
            "reproduccion_token": token_reproduccion(video.pk),
        },
    )


def actor_related_links(actor, *, limit_actors=12, limit_categories=8):
    """Actores con los que comparte escena y sus categorías más frecuentes, para enlazar desde la ficha."""
    public_ids = actor.videos.publicos().exclude(video="").values("pk")
    co_stars = (
        Actor.objects.filter(estado=EstadoRevision.APROBADO, videos__in=public_ids)
        .exclude(pk=actor.pk)
        .annotate(shared=Count("videos", filter=Q(videos__in=public_ids), distinct=True))
        .order_by("-shared", "nombre")[:limit_actors]
    )
    categories = (
        Categoria.objects.filter(videos__in=public_ids)
        .exclude(slug__in=indexacion.categorias_excluidas())
        .annotate(shared=Count("videos", filter=Q(videos__in=public_ids), distinct=True))
        .order_by("-shared", "nombre")[:limit_categories]
    )
    return (
        [(item.nombre, item.get_absolute_url()) for item in co_stars],
        [(item.nombre_local, item.get_absolute_url()) for item in categories],
    )


@require_safe
def actor_detail(request, id, slug):
    actor = get_object_or_404(Actor, pk=id, estado=EstadoRevision.APROBADO)
    path = actor.get_absolute_url()
    if request.path != path:
        query = request.GET.urlencode()
        return HttpResponsePermanentRedirect(f"{path}?{query}" if query else path)

    videos = con_reproducciones(actor.videos.publicos().exclude(video="").order_by("pk"))
    try:
        page = Paginator(videos, CATALOG_PAGE_SIZE).page(request.GET.get("page", 1))
    except InvalidPage as exc:
        raise Http404(_("This profile page does not exist.")) from exc

    previous_url = ""
    if page.has_previous():
        previous = page.previous_page_number()
        previous_url = f"{path}?page={previous}" if previous > 1 else path
    canonical_path = f"{path}?page={page.number}" if page.number > 1 else path
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    biography = actor.biografia_en(request.LANGUAGE_CODE)
    total_videos = page.paginator.count
    actor_description = (
        summarize_meta_description(biography)
        if (biography or "").strip()
        else _("Watch free HD porn videos featuring %(name)s on SoplaX. Stream full-length scenes updated daily.") % {"name": actor.nombre}
    )
    seo = resolve_seo(
        SEOContext(
            PageType.ACTOR,
            title=actor.nombre,
            description=actor_description,
            page_name=actor.nombre,
            page_number=page.number,
            canonical=canonical_url,
            public_url=canonical_url,
            language=request.LANGUAGE_CODE,
            og_type="profile",
            robots=indexacion.robots(total_videos, actor.biografia),
            default_title=ngettext(
                "%(name)s Porn Videos – %(count)s Free HD Scene",
                "%(name)s Porn Videos – %(count)s Free HD Scenes",
                total_videos,
            ) % {"name": actor.nombre, "count": total_videos} if total_videos else "",
        )
    )
    aliases = ()
    if page.number == 1:
        aliases = tuple(
            actor.alias_profesionales.filter(estado=EstadoRevision.APROBADO).values_list("nombre", flat=True)
        )
    portrait, gallery = None, []
    if not request.sfw_active:
        assets = actor.recursos_metadatos.filter(
            estado=EstadoRevision.APROBADO, tipo__in=("retrato", "galeria"),
        ).exclude(archivo="").exclude(autorizacion="")
        for asset in assets:
            if asset.tipo == RecursoMetadato.Tipo.RETRATO and portrait is None:
                portrait = asset.archivo
            elif asset.tipo == RecursoMetadato.Tipo.GALERIA:
                gallery.append(asset.archivo)
    co_stars, top_categories = actor_related_links(actor) if page.number == 1 else ([], [])
    return render(request, "actor_detail.html", {
        "actor": actor,
        "biography": biography,
        "co_stars": co_stars,
        "top_categories": top_categories,
        "follow_state": actor_follow_context(request, actor),
        "portrait": portrait,
        "gallery": gallery,
        "page": page,
        "canonical_url": canonical_url,
        "seo": seo,
        "structured_data": actor_structured_data(
            actor, seo, canonical_url=canonical_url, aliases=aliases,
        ) if page.number == 1 else (),
        "breadcrumbs": [
            (_("Home"), reverse("home")),
            (_("Performers"), reverse("actors_index")),
            (actor.nombre, path),
        ],
        "previous_page_url": previous_url,
        "next_page_url": f"{path}?page={page.next_page_number()}" if page.has_next() else "",
    })


@require_safe
def redirect_(request):
    return render(request, "redirect.html", {"public_home_url": settings.PUBLIC_BASE_URL + reverse("home")})
