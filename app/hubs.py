"""Public indexable SEO hub views: categories, performers, studios, popular & latest."""
import random
from urllib.parse import urlencode

from django.conf import settings
from django.core.paginator import InvalidPage, Paginator
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, HttpResponsePermanentRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _, ngettext
from django.views.decorators.http import require_safe

from .models import Actor, Categoria, EstadoRevision, Estudio, RecursoMetadato, Videos
from .reproducciones import con_reproducciones, ordenar_mas_recientes, ordenar_por_popularidad
from .seo.metadata import SEOContext, resolve as resolve_seo
from .seo.reports import page_context
from .seo.rules import PageType, summarize_meta_description
from .seo.structured_data import collection_structured_data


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
    base = Categoria.objects.annotate(
        video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True),
    )
    if exclude_pk is not None:
        base = base.exclude(pk=exclude_pk)
    rich = list(base.filter(video_count__gte=_min_category_videos()).order_by("-video_count", "nombre")[:limit])
    if rich:
        return rich
    return list(base.filter(video_count__gte=1).order_by("-video_count", "nombre")[:limit])


def _category_covers(categories):
    """Pick one public thumbnail per category, rotating daily without repeating a video on the page."""
    ids = [category.pk for category in categories]
    if not ids:
        return {}
    candidates = {}
    rows = (
        Videos.categorias.through.objects.filter(
            categoria_id__in=ids,
            videos_id__in=public_videos_qs().exclude(miniatura="").values("pk"),
        )
        .order_by("categoria_id", "videos_id")
        .values_list("categoria_id", "videos_id")
    )
    for category_id, video_id in rows:
        candidates.setdefault(category_id, []).append(video_id)
    day = timezone.localdate().isoformat()
    used, chosen = set(), {}
    # Scarce categories choose first so large ones absorb the collisions.
    for category_id in sorted(candidates, key=lambda pk: (len(candidates[pk]), pk)):
        pool = candidates[category_id]
        start = random.Random(f"{day}:{category_id}").randrange(len(pool))
        rotated = pool[start:] + pool[:start]
        pick = next((video_id for video_id in rotated if video_id not in used), rotated[0])
        used.add(pick)
        chosen[category_id] = pick
    videos = Videos.objects.only("pk", "miniatura").in_bulk(set(chosen.values()))
    return {category_id: videos[video_id] for category_id, video_id in chosen.items() if video_id in videos}


def _item_list_entries(items, *, label_attr="nombre"):
    base = settings.PUBLIC_BASE_URL
    return [(getattr(item, label_attr), f"{base}{item.get_absolute_url()}") for item in items]


def _absolute_breadcrumbs(crumbs):
    base = settings.PUBLIC_BASE_URL
    return [(label, f"{base}{path}") for label, path in crumbs]


@require_safe
def categories_index(request):
    annotated = Categoria.objects.annotate(
        video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True),
    )
    min_videos = _min_category_videos()
    items = annotated.filter(video_count__gte=min_videos).order_by("-video_count", "nombre")
    if min_videos > 1 and not items.exists():
        items = annotated.filter(video_count__gte=1).order_by("-video_count", "nombre")
    page = _paginate(items, request, DIRECTORY_PAGE_SIZE, _("This categories page does not exist."))
    categories = list(page.object_list)
    covers = _category_covers(categories)
    for category in categories:
        category.cover = covers.get(category.pk)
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
            items=_item_list_entries(categories),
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
    category = get_object_or_404(Categoria, slug=slug)
    videos = ordenar_mas_recientes(con_reproducciones(public_videos_qs().filter(categorias=category)))
    page = _paginate(videos, request, HUB_PAGE_SIZE, _("This category page does not exist."))
    base_path = category.get_absolute_url()
    canonical_path, previous_url, next_url = _pagination_links(base_path, page)
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    total = page.paginator.count
    indexable = total >= _min_category_videos()
    description = (
        summarize_meta_description(category.descripcion)
        if (category.descripcion or "").strip()
        else ngettext(
            "Watch 1 free HD %(name)s porn video on SoplaX. Full scene updated daily.",
            "Watch %(count)s free HD %(name)s porn videos on SoplaX. Full scenes updated daily.",
            total,
        ) % {"name": category.nombre, "count": total}
    )
    seo = resolve_seo(
        SEOContext(
            PageType.CATEGORY,
            title=category.nombre,
            description=description,
            page_name=category.nombre,
            page_number=page.number,
            canonical=canonical_url,
            public_url=canonical_url,
            robots="" if indexable else "noindex, follow",
            language=request.LANGUAGE_CODE,
        )
    )
    breadcrumbs = [
        (_("Home"), reverse("home")),
        (_("Categories"), reverse("categories_index")),
        (category.nombre, base_path),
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
            "heading": category.nombre,
            "lead": category.descripcion,
            "videos": page.object_list,
            "page": page,
            "related_heading": _("More categories"),
            "related_links": [(item.nombre, item.get_absolute_url()) for item in _top_categories(12, exclude_pk=category.pk)],
            "canonical_url": canonical_url,
            "seo": seo,
            "structured_data": structured_data,
            "breadcrumbs": breadcrumbs,
            "previous_page_url": previous_url,
            "next_page_url": next_url,
        },
    )


@require_safe
def actors_index(request):
    query = request.GET.get("q", "").strip()[:100]
    items = (
        Actor.objects.filter(estado=EstadoRevision.APROBADO)
        .annotate(video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True))
        .filter(video_count__gte=1)
    )
    if query:
        items = items.filter(Q(nombre__icontains=query) | Q(alias_profesionales__nombre__icontains=query, alias_profesionales__estado=EstadoRevision.APROBADO)).distinct()
    items = items.order_by("-video_count", "nombre")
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
    extra = {"q": query} if query else None
    canonical_path, previous_url, next_url = _pagination_links(base_path, page, extra=extra)
    canonical_url = "" if query else f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    if query:
        seo = resolve_seo(
            SEOContext(
                PageType.CATALOG,
                title=_("Performer search results"),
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
        if not query and page.number == 1
        else ()
    )
    return render(
        request,
        "hub_directory.html",
        {
            "hub_kind": "actors",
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


@require_safe
def studios_index(request):
    items = (
        Estudio.objects.filter(estado=EstadoRevision.APROBADO)
        .select_related("red")
        .annotate(video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True))
        .filter(video_count__gte=1)
        .order_by("-video_count", "nombre")
    )
    page = _paginate(items, request, DIRECTORY_PAGE_SIZE, _("This studios page does not exist."))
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
            items=_item_list_entries(page.object_list),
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
            "items": page.object_list,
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

    videos = ordenar_mas_recientes(
        con_reproducciones(
            public_videos_qs().filter(Q(estudio=studio) | Q(estudio__red=studio)).distinct()
        )
    )
    page = _paginate(videos, request, HUB_PAGE_SIZE, _("This studio page does not exist."))
    canonical_path, previous_url, next_url = _pagination_links(base_path, page)
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    total = page.paginator.count
    description = (
        summarize_meta_description(studio.descripcion)
        if (studio.descripcion or "").strip()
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
            robots="noindex, follow" if total == 0 else "",
            language=request.LANGUAGE_CODE,
        )
    )
    related_links = []
    if studio.red and studio.red.estado == EstadoRevision.APROBADO:
        related_links.append((studio.red.nombre, studio.red.get_absolute_url()))
    for child in studio.sitios.filter(estado=EstadoRevision.APROBADO).order_by("nombre")[:12]:
        related_links.append((child.nombre, child.get_absolute_url()))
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
    return render(
        request,
        "hub_videos.html",
        {
            "hub_kind": "studio",
            "eyebrow": _("Studio"),
            "heading": studio.nombre,
            "lead": studio.descripcion,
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
            "eyebrow": eyebrow,
            "heading": heading,
            "lead": lead,
            "videos": page.object_list,
            "page": page,
            "related_heading": _("Popular categories"),
            "related_links": [(item.nombre, item.get_absolute_url()) for item in _top_categories(12)],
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
        ordering=ordenar_mas_recientes,
    )
