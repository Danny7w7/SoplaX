"""Public indexable SEO hub views: categories, performers, studios, positions, popular & latest."""
from urllib.parse import urlencode

from django.conf import settings
from django.core.paginator import InvalidPage, Paginator
from django.db.models import Count, Q
from django.http import Http404, HttpResponsePermanentRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_safe

from .models import Actor, Categoria, EstadoRevision, Estudio, Postura, RecursoMetadato, Videos
from .reproducciones import con_reproducciones, ordenar_mas_recientes, ordenar_por_popularidad
from .seo.metadata import SEOContext, resolve as resolve_seo
from .seo.reports import page_context
from .seo.rules import PageType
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


def _top_categories(limit=12, exclude_pk=None):
    qs = Categoria.objects.annotate(
        video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True),
    ).filter(video_count__gte=1)
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    return list(qs.order_by("-video_count", "nombre")[:limit])


def _item_list_entries(items, *, label_attr="nombre"):
    base = settings.PUBLIC_BASE_URL
    return [(getattr(item, label_attr), f"{base}{item.get_absolute_url()}") for item in items]


def _absolute_breadcrumbs(crumbs):
    base = settings.PUBLIC_BASE_URL
    return [(label, f"{base}{path}") for label, path in crumbs]


@require_safe
def categories_index(request):
    items = (
        Categoria.objects.annotate(
            video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True),
        )
        .filter(video_count__gte=1)
        .order_by("-video_count", "nombre")
    )
    page = _paginate(items, request, DIRECTORY_PAGE_SIZE, _("This categories page does not exist."))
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
            items=_item_list_entries(page.object_list),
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
            "heading": _("Adult Video Categories"),
            "lead": _("Browse curated HD adult video categories on SoplaX."),
            "empty_message": _("No categories with public videos yet."),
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
def category_detail(request, slug):
    category = get_object_or_404(Categoria, slug=slug)
    videos = ordenar_mas_recientes(con_reproducciones(public_videos_qs().filter(categorias=category)))
    page = _paginate(videos, request, HUB_PAGE_SIZE, _("This category page does not exist."))
    base_path = category.get_absolute_url()
    canonical_path, previous_url, next_url = _pagination_links(base_path, page)
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    total = page.paginator.count
    description = category.descripcion or _(
        "Watch free HD %(name)s adult videos on SoplaX. Explore %(count)s full scenes updated daily."
    ) % {"name": category.nombre, "count": total}
    seo = resolve_seo(
        SEOContext(
            PageType.CATEGORY,
            title=category.nombre,
            description=description,
            page_name=category.nombre,
            page_number=page.number,
            canonical=canonical_url,
            public_url=canonical_url,
            robots="noindex, follow" if total == 0 else "",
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
        if page.number == 1 and total > 0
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
            "heading": _("Adult Performers"),
            "lead": _("Explore performers and pornstars with full HD video collections on SoplaX."),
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
            "heading": _("Adult Studios & Networks"),
            "lead": _("Stream full HD scenes organized by verified studios and networks on SoplaX."),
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
    description = studio.descripcion or _(
        "Watch %(count)s HD adult videos from %(name)s on SoplaX."
    ) % {"name": studio.nombre, "count": total}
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
    items = (
        Postura.objects.annotate(
            video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True),
        )
        .filter(video_count__gte=1)
        .order_by("-video_count", "nombre")
    )
    page = _paginate(items, request, DIRECTORY_PAGE_SIZE, _("This positions page does not exist."))
    base_path = reverse("positions_index")
    canonical_path, previous_url, next_url = _pagination_links(base_path, page)
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    seo = resolve_seo(
        page_context("positions", language=request.LANGUAGE_CODE, page_number=page.number, canonical=canonical_url, public_url=canonical_url)
    )
    breadcrumbs = [(_("Home"), reverse("home")), (_("Positions"), base_path)]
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
            "hub_kind": "positions",
            "eyebrow": _("Browse by style"),
            "heading": _("Sex Positions & Tags"),
            "lead": _("Explore adult videos organized by position and scene style on SoplaX."),
            "empty_message": _("No positions with public videos yet."),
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
def position_detail(request, slug):
    position = get_object_or_404(Postura, slug=slug)
    videos = ordenar_mas_recientes(con_reproducciones(public_videos_qs().filter(posturas=position)))
    page = _paginate(videos, request, HUB_PAGE_SIZE, _("This position page does not exist."))
    base_path = position.get_absolute_url()
    canonical_path, previous_url, next_url = _pagination_links(base_path, page)
    canonical_url = f"{settings.PUBLIC_BASE_URL}{canonical_path}"
    total = page.paginator.count
    min_videos = getattr(settings, "SEO_POSITION_MIN_INDEXABLE_VIDEOS", 2)
    indexable = total >= min_videos
    description = _(
        "Watch %(count)s HD %(name)s adult videos on SoplaX. Updated daily with fast streaming."
    ) % {"name": position.nombre, "count": total}
    seo = resolve_seo(
        SEOContext(
            PageType.POSITION,
            title=position.nombre,
            description=description,
            page_name=position.nombre,
            page_number=page.number,
            canonical=canonical_url,
            public_url=canonical_url,
            robots="" if indexable else "noindex, follow",
            language=request.LANGUAGE_CODE,
        )
    )
    related_positions = list(
        Postura.objects.exclude(pk=position.pk)
        .annotate(video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True))
        .filter(video_count__gte=1)
        .order_by("-video_count", "nombre")[:12]
    )
    breadcrumbs = [
        (_("Home"), reverse("home")),
        (_("Positions"), reverse("positions_index")),
        (position.nombre, base_path),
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
            "hub_kind": "position",
            "eyebrow": _("Position"),
            "heading": position.nombre,
            "lead": "",
            "videos": page.object_list,
            "page": page,
            "related_heading": _("More positions"),
            "related_links": [(item.nombre, item.get_absolute_url()) for item in related_positions],
            "canonical_url": canonical_url,
            "seo": seo,
            "structured_data": structured_data,
            "breadcrumbs": breadcrumbs,
            "previous_page_url": previous_url,
            "next_page_url": next_url,
        },
    )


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
        heading=_("Popular Adult Videos"),
        lead=_("Top HD adult videos on SoplaX ranked by viewer activity."),
        ordering=ordenar_por_popularidad,
    )


@require_safe
def latest_videos(request):
    return _discovery_feed(
        request,
        key="latest",
        eyebrow=_("Fresh releases"),
        heading=_("Latest Adult Videos"),
        lead=_("Newest HD adult videos added to the SoplaX catalog."),
        ordering=ordenar_mas_recientes,
    )
