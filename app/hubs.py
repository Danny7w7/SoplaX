"""Public indexable SEO hub views: categories, performers, studios, popular & latest."""
from urllib.parse import urlencode

from django.conf import settings
from django.core.paginator import InvalidPage, Paginator
from django.db.models import BigIntegerField, Count, F, Func, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce, Lower
from django.http import Http404, HttpResponse, HttpResponsePermanentRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.translation import gettext as _, gettext_lazy, ngettext, pgettext_lazy
from django.views.decorators.http import require_safe

from .category_covers import category_cover_urls
from .models import (
    Actor, Categoria, EstadoRevision, Estudio, RecursoMetadato, RedireccionCategoria, ReproduccionesDiarias, Videos,
)
from .play_ads import get_catalog_ad_layout
from .reproducciones import (
    con_reproducciones, ordenar_catalogo_inicio, ordenar_mas_recientes, ordenar_por_popularidad,
    ordenar_recientes_destacados,
)
from .seo import indexacion
from .seo.metadata import SEOContext, resolve as resolve_seo
from .seo.reports import page_context
from .seo.rules import PageType, summarize_meta_description
from .seo.structured_data import collection_structured_data
from .video_slider import video_slider_configuration


HUB_PAGE_SIZE = 24
DIRECTORY_PAGE_SIZE = 36


def public_videos_qs():
    return Videos.objects.publicos().exclude(video="")


def public_videos_relation_filter(prefix="videos"):
    """Filter expression matching public playable videos across a reverse relation."""
    from django.utils import timezone

    today = timezone.localdate()
    return (
        ~Q(**{f"{prefix}__video": ""})
        & (
            Q(**{f"{prefix}__derechos__isnull": True})
            | (
                Q(
                    **{
                        f"{prefix}__derechos__estado": EstadoRevision.APROBADO,
                        f"{prefix}__derechos__distribucion": True,
                        f"{prefix}__derechos__mayoria_edad": True,
                        f"{prefix}__derechos__consentimiento": True,
                        f"{prefix}__derechos__restricciones": "",
                    }
                )
                & (
                    Q(**{f"{prefix}__derechos__vence__isnull": True})
                    | Q(**{f"{prefix}__derechos__vence__gte": today})
                )
                & (
                    ~Q(**{f"{prefix}__derechos__referencia_privada": ""})
                    | ~Q(**{f"{prefix}__derechos__evidencia": ""})
                )
            )
        )
    )


def _paginate(queryset, request, page_size, not_found_message):
    try:
        return Paginator(queryset, page_size).page(request.GET.get("page", 1))
    except InvalidPage as exc:
        raise Http404(not_found_message) from exc


def _page_url(base_path, page_number=1, extra=None):
    params = dict(extra or {})
    if page_number != 1:
        params["page"] = page_number
    return f"{base_path}?{urlencode(params)}" if params else base_path


def _pagination_links(base_path, page, extra=None):
    canonical_path = _page_url(base_path, page.number, extra=None)
    previous_url = _page_url(base_path, page.previous_page_number(), extra=extra) if page.has_previous() else ""
    next_url = _page_url(base_path, page.next_page_number(), extra=extra) if page.has_next() else ""
    return canonical_path, previous_url, next_url


def _min_category_videos():
    return getattr(settings, "SEO_CATEGORY_MIN_INDEXABLE_VIDEOS", 2)


def _gone_response():
    response = HttpResponse("Gone", status=410, content_type="text/plain; charset=utf-8")
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Cache-Control"] = "public, max-age=86400"
    return response


def _top_categories(limit=12, exclude_pk=None):
    base = Categoria.objects.exclude(slug__in=indexacion.categorias_excluidas()).annotate(
        video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True),
    )
    if exclude_pk is not None:
        base = base.exclude(pk=exclude_pk)
    rich = list(base.filter(video_count__gte=_min_category_videos()).order_by("-video_count", "nombre")[:limit])
    if rich:
        return rich
    return list(base.filter(video_count__gte=1).order_by("-video_count", "nombre")[:limit])


def _item_list_entries(items, *, label_attr="nombre"):
    base = settings.PUBLIC_BASE_URL
    return [(getattr(item, label_attr), f"{base}{item.get_absolute_url()}") for item in items]


def _absolute_breadcrumbs(crumbs):
    base = settings.PUBLIC_BASE_URL
    return [(label, f"{base}{path}") for label, path in crumbs]


@require_safe
def categories_index(request):
    annotated = Categoria.objects.exclude(slug__in=indexacion.categorias_excluidas()).annotate(
        video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True),
    )
    min_videos = _min_category_videos()
    items = annotated.filter(video_count__gte=min_videos).order_by("-video_count", "nombre")
    if min_videos > 1 and not items.exists():
        items = annotated.filter(video_count__gte=1).order_by("-video_count", "nombre")
    page = _paginate(items, request, DIRECTORY_PAGE_SIZE, _("This categories page does not exist."))
    categories = list(page.object_list)
    covers = category_cover_urls(categories)
    for category in categories:
        category.cover_url = covers.get(category.pk, "")
    base_path = reverse("categories_index")
    canonical_path, previous_url, next_url = _pagination_links(base_path, page)
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    seo = resolve_seo(
        page_context("categories", language=request.LANGUAGE_CODE, page_number=page.number, canonical=canonical_url, public_url=canonical_url)
    )
    breadcrumbs = [(_("Home"), reverse("home")), (_("Categories"), base_path)]
    structured_data = (
        collection_structured_data(
            seo.title,
            seo.description,
            canonical_url=canonical_url,
            language=request.LANGUAGE_CODE,
            breadcrumbs=_absolute_breadcrumbs(breadcrumbs),
            items=_item_list_entries(categories, label_attr="nombre_local"),
        )
        if page.number == 1
        else ()
    )
    return render(
        request,
        "hub_directory.html",
        {
            "hub_kind": "categories",
            "eyebrow": _("Explore by niche"),
            "heading": _("Free HD Porn Categories"),
            "lead": _("Browse curated free HD porn categories and full-length scenes on SoplaX."),
            "empty_message": _("No categories with public videos yet."),
            "page": page,
            "items": categories,
            "canonical_url": canonical_url,
            "seo": seo,
            "structured_data": structured_data,
            "breadcrumbs": breadcrumbs,
            "previous_page_url": previous_url,
            "next_page_url": next_url,
        },
    )


@require_safe
def category_detail(request, slug):
    category = Categoria.objects.filter(slug=slug).first()
    if category is None:
        redirect = get_object_or_404(RedireccionCategoria.objects.select_related("destino"), slug=slug)
        query = request.GET.urlencode()
        target = redirect.destino.get_absolute_url()
        return HttpResponsePermanentRedirect(f"{target}?{query}" if query else target)
    # Same mix as the home: newest first, with some of the category's most viewed slipped in.
    videos = ordenar_catalogo_inicio(con_reproducciones(public_videos_qs().filter(categorias=category)))
    page = _paginate(videos, request, HUB_PAGE_SIZE, _("This category page does not exist."))
    base_path = category.get_absolute_url()
    canonical_path, previous_url, next_url = _pagination_links(base_path, page)
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    total = page.paginator.count
    language = request.LANGUAGE_CODE
    name = category.nombre_en(language)
    lead = category.descripcion_en(language)
    indexable = indexacion.es_indexable(total, category.descripcion, slug_categoria=category.slug)
    description = (
        summarize_meta_description(lead)
        if (lead or "").strip()
        else ngettext(
            "Watch 1 free HD %(name)s porn video on SoplaX. Full scene updated daily.",
            "Watch %(count)s free HD %(name)s porn videos on SoplaX. Full scenes updated daily.",
            total,
        ) % {"name": name, "count": total}
    )
    seo = resolve_seo(
        SEOContext(
            PageType.CATEGORY,
            title=name,
            description=description,
            page_name=name,
            page_number=page.number,
            canonical=canonical_url,
            public_url=canonical_url,
            robots="" if indexable else indexacion.ROBOTS_NO_INDEXABLE,
            language=request.LANGUAGE_CODE,
        )
    )
    breadcrumbs = [
        (_("Home"), reverse("home")),
        (_("Categories"), reverse("categories_index")),
        (name, base_path),
    ]
    structured_data = (
        collection_structured_data(
            seo.title,
            seo.description,
            canonical_url=canonical_url,
            language=request.LANGUAGE_CODE,
            breadcrumbs=_absolute_breadcrumbs(breadcrumbs),
            items=_item_list_entries(page.object_list),
        )
        if page.number == 1 and indexable
        else ()
    )
    return render(
        request,
        "hub_videos.html",
        {
            "hub_kind": "category",
            "eyebrow": _("Category"),
            "heading": name,
            "lead": lead,
            "videos": page.object_list,
            "page": page,
            "related_heading": _("More categories"),
            "related_links": [(item.nombre_local, item.get_absolute_url()) for item in _top_categories(12, exclude_pk=category.pk)],
            "canonical_url": canonical_url,
            "seo": seo,
            "structured_data": structured_data,
            "breadcrumbs": breadcrumbs,
            "previous_page_url": previous_url,
            "next_page_url": next_url,
        },
    )


# Pestañas del directorio de actores: la primera de cada lista es la vista por defecto.
ACTOR_GENDER_TABS = (
    ("women", gettext_lazy("Actresses"), Actor.Genero.MUJER),
    ("men", gettext_lazy("Actors"), Actor.Genero.HOMBRE),
    ("all", pgettext_lazy("performers tab", "All"), None),
)
ACTOR_SORTS = (
    ("popular", gettext_lazy("Popular")),
    ("videos", gettext_lazy("Most videos")),
    ("name", gettext_lazy("A–Z")),
)


def _sum_subquery(queryset, field):
    """SUM sin GROUP BY dentro de una subconsulta correlacionada; 0 si no hay filas."""
    total = queryset.order_by().annotate(_total=Func(F(field), function="SUM")).values("_total")[:1]
    return Coalesce(Subquery(total), Value(0), output_field=BigIntegerField())


def _actor_popularity():
    """Interés total de los videos públicos del actor: el mismo criterio («aperturas» + reproducciones) que Popular."""
    videos = public_videos_qs().filter(actores=OuterRef("pk"))
    plays = ReproduccionesDiarias.objects.filter(video__actores=OuterRef("pk"), video__in=public_videos_qs())
    return _sum_subquery(videos, "visitas") + _sum_subquery(plays, "total")


def _choice(value, options):
    keys = [option[0] for option in options]
    return value if value in keys else keys[0]


def _actor_view_params(gender, sort):
    """Parámetros de la URL del directorio; los valores por defecto no se escriben."""
    params = {}
    if gender != ACTOR_GENDER_TABS[0][0]:
        params["show"] = gender
    if sort != ACTOR_SORTS[0][0]:
        params["sort"] = sort
    return params


@require_safe
def actors_index(request):
    query = request.GET.get("q", "").strip()[:100]
    gender = _choice(request.GET.get("show", ""), ACTOR_GENDER_TABS)
    sort = _choice(request.GET.get("sort", ""), ACTOR_SORTS)
    items = (
        Actor.objects.filter(estado=EstadoRevision.APROBADO)
        .annotate(video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True))
        .filter(video_count__gte=1)
    )
    gender_value = next(value for key, _label, value in ACTOR_GENDER_TABS if key == gender)
    if gender_value:
        items = items.filter(genero=gender_value)
    if query:
        items = items.filter(Q(nombre__icontains=query) | Q(alias_profesionales__nombre__icontains=query, alias_profesionales__estado=EstadoRevision.APROBADO)).distinct()
    if sort == "popular":
        items = items.annotate(popularity=_actor_popularity()).order_by("-popularity", "-video_count", Lower("nombre"), "pk")
    elif sort == "videos":
        items = items.order_by("-video_count", Lower("nombre"), "pk")
    else:
        items = items.order_by(Lower("nombre"), "pk")
    page = _paginate(items, request, DIRECTORY_PAGE_SIZE, _("This performers page does not exist."))
    actors = list(page.object_list)
    portraits = {}
    if actors and not request.sfw_active:
        actor_ids = [actor.pk for actor in actors]
        assets = (
            RecursoMetadato.objects.filter(
                actor_id__in=actor_ids,
                estado=EstadoRevision.APROBADO,
                tipo=RecursoMetadato.Tipo.RETRATO,
            )
            .exclude(archivo="")
            .exclude(autorizacion="")
            .order_by("orden", "pk")
        )
        for asset in assets:
            portraits.setdefault(asset.actor_id, asset.archivo)
    for actor in actors:
        actor.public_portrait = portraits.get(actor.pk)

    base_path = reverse("actors_index")
    view_params = _actor_view_params(gender, sort)
    search = {"q": query} if query else {}
    extra = {**view_params, **search}
    canonical_path, previous_url, next_url = _pagination_links(base_path, page, extra=extra)
    # Solo la vista por defecto (Actrices · Popular) es indexable; las demás pestañas y órdenes reordenan el mismo catálogo.
    default_view = not query and not view_params
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}" if default_view else ""
    gender_tabs = [
        {"label": label, "url": _page_url(base_path, extra={**_actor_view_params(key, sort), **search}), "current": key == gender}
        for key, label, _value in ACTOR_GENDER_TABS
    ]
    sort_options = [
        {"label": label, "url": _page_url(base_path, extra={**_actor_view_params(gender, key), **search}), "current": key == sort}
        for key, label in ACTOR_SORTS
    ]
    if not default_view:
        seo = resolve_seo(
            SEOContext(
                PageType.CATALOG,
                title=_("Performer search results") if query else _("Performers"),
                page_name=_("Performers"),
                page_number=page.number,
                robots="noindex, follow",
                language=request.LANGUAGE_CODE,
            )
        )
    else:
        seo = resolve_seo(
            page_context("actors", language=request.LANGUAGE_CODE, page_number=page.number, canonical=canonical_url, public_url=canonical_url)
        )
    breadcrumbs = [(_("Home"), reverse("home")), (_("Performers"), base_path)]
    structured_data = (
        collection_structured_data(
            seo.title,
            seo.description,
            canonical_url=canonical_url,
            language=request.LANGUAGE_CODE,
            breadcrumbs=_absolute_breadcrumbs(breadcrumbs),
            items=_item_list_entries(actors),
        )
        if default_view and page.number == 1
        else ()
    )
    return render(
        request,
        "hub_directory.html",
        {
            "hub_kind": "actors",
            "gender_tabs": gender_tabs,
            "sort_options": sort_options,
            "view_params": view_params,
            "search_clear_url": _page_url(base_path, extra=view_params),
            "eyebrow": _("Verified profiles"),
            "heading": _("Verified Pornstars & Performers"),
            "lead": _("Explore verified pornstars and performers with full-length HD video collections completely free on SoplaX."),
            "empty_message": _("No performers found."),
            "searchable": True,
            "search_query": query,
            "search_placeholder": _("Filter performers by name…"),
            "search_action": base_path,
            "page": page,
            "items": actors,
            "canonical_url": canonical_url,
            "seo": seo,
            "structured_data": structured_data,
            "breadcrumbs": breadcrumbs,
            "previous_page_url": previous_url,
            "next_page_url": next_url,
        },
    )


def studio_logos(studio_ids):
    """Logo propio aprobado de cada estudio, en una sola consulta. Un logo no es explícito: se muestra con SFW."""
    logos = {}
    assets = (
        RecursoMetadato.objects.filter(
            estudio_id__in=studio_ids,
            estado=EstadoRevision.APROBADO,
            tipo=RecursoMetadato.Tipo.LOGO,
        )
        .exclude(archivo="")
        .exclude(autorizacion="")
        .order_by("orden", "pk")
    )
    for asset in assets:
        logos.setdefault(asset.estudio_id, asset.archivo)
    return logos


def studio_rollup():
    """Agrupa los estudios aprobados bajo su red aprobada más alta.

    Devuelve ``(studios, top_of)``: ``studios`` mapea cada pk a su estudio, anotado con
    ``direct_count`` (videos públicos propios) y, en los de nivel superior, con
    ``video_count`` (propios y de todos sus sitios) y ``site_count`` (sitios con videos).
    ``top_of`` mapea cada pk a su estudio de nivel superior. Un sitio cuya red no está aprobada queda como independiente.
    """
    studios = {
        studio.pk: studio
        for studio in Estudio.objects.filter(estado=EstadoRevision.APROBADO)
        .annotate(direct_count=Count("videos", filter=public_videos_relation_filter(), distinct=True))
        .only("pk", "nombre", "descripcion", "descripcion_es", "red_id")
    }

    def top(studio):
        seen = {studio.pk}
        while studio.red_id in studios and studio.red_id not in seen:
            seen.add(studio.red_id)
            studio = studios[studio.red_id]
        return studio

    top_of = {pk: top(studio) for pk, studio in studios.items()}
    for studio in studios.values():
        studio.video_count = 0
        studio.site_count = 0
    for pk, studio in studios.items():
        root = top_of[pk]
        root.video_count += studio.direct_count
        if pk != root.pk and studio.direct_count:
            root.site_count += 1
    return studios, top_of


def _descendant_ids(root_pk, studios):
    """El pk del estudio y los de todos los estudios aprobados que cuelgan de él por ``red``."""
    children = {}
    for pk, studio in studios.items():
        children.setdefault(studio.red_id, []).append(pk)
    found, pending = {root_pk}, [root_pk]
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in found:
                found.add(child)
                pending.append(child)
    return found


@require_safe
def studios_index(request):
    studios_by_pk, top_of = studio_rollup()
    items = sorted(
        (studio for pk, studio in studios_by_pk.items() if top_of[pk] is studio and studio.video_count >= 1),
        key=lambda studio: (-studio.video_count, studio.nombre.casefold(), studio.pk),
    )
    page = _paginate(items, request, DIRECTORY_PAGE_SIZE, _("This studios page does not exist."))
    studios = list(page.object_list)
    logos = studio_logos([studio.pk for studio in studios]) if studios else {}
    for studio in studios:
        studio.public_logo = logos.get(studio.pk)
    base_path = reverse("studios_index")
    canonical_path, previous_url, next_url = _pagination_links(base_path, page)
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    seo = resolve_seo(
        page_context("studios", language=request.LANGUAGE_CODE, page_number=page.number, canonical=canonical_url, public_url=canonical_url)
    )
    breadcrumbs = [(_("Home"), reverse("home")), (_("Studios"), base_path)]
    structured_data = (
        collection_structured_data(
            seo.title,
            seo.description,
            canonical_url=canonical_url,
            language=request.LANGUAGE_CODE,
            breadcrumbs=_absolute_breadcrumbs(breadcrumbs),
            items=_item_list_entries(studios),
        )
        if page.number == 1
        else ()
    )
    return render(
        request,
        "hub_directory.html",
        {
            "hub_kind": "studios",
            "eyebrow": _("Studios & networks"),
            "heading": _("Premium Porn Studios & Networks"),
            "lead": _("Stream full-length premium HD scenes organized by verified studios and networks completely free on SoplaX."),
            "empty_message": _("No studios with public videos yet."),
            "page": page,
            "items": studios,
            "canonical_url": canonical_url,
            "seo": seo,
            "structured_data": structured_data,
            "breadcrumbs": breadcrumbs,
            "previous_page_url": previous_url,
            "next_page_url": next_url,
        },
    )


@require_safe
def studio_detail(request, slug, id):
    studio = get_object_or_404(
        Estudio.objects.select_related("red", "superior"),
        pk=id,
        estado=EstadoRevision.APROBADO,
    )
    base_path = studio.get_absolute_url()
    if request.path != base_path:
        query = request.GET.urlencode()
        return HttpResponsePermanentRedirect(f"{base_path}?{query}" if query else base_path)

    studios_by_pk, _top_of = studio_rollup()
    member_ids = _descendant_ids(studio.pk, studios_by_pk)
    videos = ordenar_mas_recientes(con_reproducciones(public_videos_qs().filter(estudio_id__in=member_ids)))
    page = _paginate(videos, request, HUB_PAGE_SIZE, _("This studio page does not exist."))
    canonical_path, previous_url, next_url = _pagination_links(base_path, page)
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    total = page.paginator.count
    lead = studio.descripcion_en(request.LANGUAGE_CODE)
    # Un actor con el mismo nombre (p. ej. Jules Jordan) tendría el mismo título: se aclara que es el estudio.
    same_name_actor = Actor.objects.filter(estado=EstadoRevision.APROBADO, nombre__iexact=studio.nombre).exists()
    description = (
        summarize_meta_description(lead)
        if (lead or "").strip()
        else ngettext(
            "Watch 1 free HD porn video from %(name)s on SoplaX.",
            "Watch %(count)s free HD porn videos from %(name)s on SoplaX.",
            total,
        ) % {"name": studio.nombre, "count": total}
    )
    seo = resolve_seo(
        SEOContext(
            PageType.STUDIO,
            title=studio.nombre,
            description=description,
            page_name=studio.nombre,
            page_number=page.number,
            canonical=canonical_url,
            public_url=canonical_url,
            robots=indexacion.robots(total, studio.descripcion),
            default_title=_("%(name)s Studio Free HD Porn Videos") % {"name": studio.nombre} if same_name_actor else "",
            language=request.LANGUAGE_CODE,
        )
    )
    related_links = []
    if studio.red and studio.red.estado == EstadoRevision.APROBADO:
        related_links.append((studio.red.nombre, studio.red.get_absolute_url()))
    sites = sorted(
        (studios_by_pk[pk] for pk in member_ids if pk != studio.pk and studios_by_pk[pk].direct_count),
        key=lambda site: (-site.direct_count, site.nombre.casefold(), site.pk),
    )
    for site in sites:
        related_links.append((site.nombre, site.get_absolute_url()))
    breadcrumbs = [
        (_("Home"), reverse("home")),
        (_("Studios"), reverse("studios_index")),
        (studio.nombre, base_path),
    ]
    structured_data = (
        collection_structured_data(
            seo.title,
            seo.description,
            canonical_url=canonical_url,
            language=request.LANGUAGE_CODE,
            breadcrumbs=_absolute_breadcrumbs(breadcrumbs),
            items=_item_list_entries(page.object_list),
        )
        if page.number == 1 and total > 0
        else ()
    )
    from .members import studio_follow_context

    return render(
        request,
        "hub_videos.html",
        {
            "hub_kind": "studio",
            "studio": studio,
            "follow_state": studio_follow_context(request, studio),
            "eyebrow": _("Studio"),
            "heading": studio.nombre,
            "logo": studio_logos([studio.pk]).get(studio.pk),
            "lead": lead,
            "videos": page.object_list,
            "page": page,
            "related_heading": _("Network & related studios"),
            "related_links": related_links,
            "canonical_url": canonical_url,
            "seo": seo,
            "structured_data": structured_data,
            "breadcrumbs": breadcrumbs,
            "previous_page_url": previous_url,
            "next_page_url": next_url,
        },
    )


@require_safe
def positions_index(request):
    return _gone_response()


@require_safe
def position_detail(request, slug):
    return _gone_response()


def _discovery_feed(request, *, key, eyebrow, heading, lead, ordering):
    videos = ordering(con_reproducciones(public_videos_qs()))
    page = _paginate(videos, request, HUB_PAGE_SIZE, _("This catalog page does not exist."))
    ads = get_catalog_ad_layout(len(page.object_list), request=request)
    request.ad_frame_origins = ads.origins
    video_slider = video_slider_configuration(request, has_videos=bool(page.object_list))
    request.video_slider_enabled = bool(video_slider)
    base_path = reverse(f"{key}_videos")
    canonical_path, previous_url, next_url = _pagination_links(base_path, page)
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    seo = resolve_seo(
        page_context(key, language=request.LANGUAGE_CODE, page_number=page.number, canonical=canonical_url, public_url=canonical_url)
    )
    breadcrumbs = [(_("Home"), reverse("home")), (heading, base_path)]
    structured_data = (
        collection_structured_data(
            seo.title,
            seo.description,
            canonical_url=canonical_url,
            language=request.LANGUAGE_CODE,
            breadcrumbs=_absolute_breadcrumbs(breadcrumbs),
            items=_item_list_entries(page.object_list),
        )
        if page.number == 1 and page.paginator.count > 0
        else ()
    )
    return render(
        request,
        "hub_videos.html",
        {
            "hub_kind": key,
            "ads": ads,
            "video_slider": video_slider,
            "eyebrow": eyebrow,
            "heading": heading,
            "lead": lead,
            "videos": page.object_list,
            "page": page,
            "related_heading": _("Popular categories"),
            "related_links": [(item.nombre_local, item.get_absolute_url()) for item in _top_categories(12)],
            "canonical_url": canonical_url,
            "seo": seo,
            "structured_data": structured_data,
            "breadcrumbs": breadcrumbs,
            "previous_page_url": previous_url,
            "next_page_url": next_url,
        },
    )


@require_safe
def popular_videos(request):
    return _discovery_feed(
        request,
        key="popular",
        eyebrow=_("Most watched"),
        heading=_("Popular Free HD Porn Videos"),
        lead=_("Most-watched premium porn videos completely free in HD on SoplaX."),
        ordering=ordenar_por_popularidad,
    )


@require_safe
def latest_videos(request):
    return _discovery_feed(
        request,
        key="latest",
        eyebrow=_("Fresh releases"),
        heading=_("Latest Free HD Porn Videos"),
        lead=_("Newest full-length premium porn videos added daily completely free in HD on SoplaX."),
        ordering=ordenar_recientes_destacados,
    )
