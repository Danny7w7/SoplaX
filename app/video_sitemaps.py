import hashlib
from xml.etree.ElementTree import Element, SubElement, register_namespace, tostring

from django.conf import settings
from django.core.cache import cache
from django.core.paginator import EmptyPage, Paginator
from django.db import connection
from django.db.models import Count
from django.http import Http404, HttpResponse
from django.urls import reverse
from django.utils.translation import override
from django.views.decorators.http import require_safe
from redis.exceptions import RedisError

from .hubs import public_videos_relation_filter
from .models import Actor, Categoria, EstadoRevision, Estudio, Videos
from .seo.rules import METADATA_DUMP_RE, plain
from .seo.structured_data import public_preview_url, public_thumbnail_url


SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"
XHTML_NAMESPACE = "http://www.w3.org/1999/xhtml"
VIDEO_NAMESPACE = "http://www.google.com/schemas/sitemap-video/1.1"
SITEMAP_CACHE_CONTROL = "public, max-age=300, stale-while-revalidate=600"
SITEMAP_CACHE_TTL = 300
SITEMAP_CACHE_ERRORS = (RedisError, OSError, ValueError)
VIDEOS_PER_SITEMAP = 10_000
ACTORS_PER_SITEMAP = 10_000
TAXONOMY_PER_SITEMAP = 10_000
DIRECTORY_SITEMAP_ROUTES = (
    "home",
    "popular_videos",
    "latest_videos",
    "categories_index",
    "actors_index",
    "studios_index",
    "privacy",
)

register_namespace("", SITEMAP_NAMESPACE)
register_namespace("xhtml", XHTML_NAMESPACE)
register_namespace("video", VIDEO_NAMESPACE)


def _public_url(path):
    return f"{settings.PUBLIC_BASE_URL}{path}"


def _video_paginator():
    videos = (
        Videos.objects.publicos()
        .exclude(video="")
        .only(
            "pk",
            "nombre",
            "descripcion",
            "nombre_es",
            "descripcion_es",
            "miniatura",
            "preview",
            "duracion_segundos",
            "duracion_original_segundos",
            "fecha_publicacion",
            "fecha_estreno",
        )
        .order_by("pk")
    )
    return Paginator(videos, VIDEOS_PER_SITEMAP)


def _actor_paginator():
    actors = (
        Actor.objects.filter(estado=EstadoRevision.APROBADO)
        .only("pk", "nombre", "actualizado_en")
        .order_by("pk")
    )
    return Paginator(actors, ACTORS_PER_SITEMAP)


def _category_paginator():
    min_videos = getattr(settings, "SEO_CATEGORY_MIN_INDEXABLE_VIDEOS", 2)
    categories = (
        Categoria.objects.annotate(
            video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True),
        )
        .filter(video_count__gte=min_videos)
        .only("pk", "slug", "nombre")
        .order_by("pk")
    )
    return Paginator(categories, TAXONOMY_PER_SITEMAP)


def _studio_paginator():
    studios = (
        Estudio.objects.filter(estado=EstadoRevision.APROBADO)
        .annotate(
            video_count=Count("videos", filter=public_videos_relation_filter(), distinct=True),
        )
        .filter(video_count__gte=1)
        .only("pk", "nombre")
        .order_by("pk")
    )
    return Paginator(studios, TAXONOMY_PER_SITEMAP)


def _add_hreflang(entry, alternates):
    for code, url in alternates.items():
        SubElement(
            entry,
            f"{{{XHTML_NAMESPACE}}}link",
            rel="alternate",
            hreflang=code,
            href=url,
        )
    default_url = alternates.get("en") or next(iter(alternates.values()), "")
    if default_url:
        SubElement(
            entry,
            f"{{{XHTML_NAMESPACE}}}link",
            rel="alternate",
            hreflang="x-default",
            href=default_url,
        )


def _add_video_metadata(entry, video, thumbnail_url, preview_url, language):
    tag = SubElement(entry, f"{{{VIDEO_NAMESPACE}}}video")
    SubElement(tag, f"{{{VIDEO_NAMESPACE}}}thumbnail_loc").text = thumbnail_url
    title = plain(video.titulo_en(language))[:100] or "SoplaX"
    raw_desc = plain(video.descripcion_en(language))
    cleaned_desc = METADATA_DUMP_RE.sub("", raw_desc).strip(" |·-") or raw_desc
    description = cleaned_desc[:2048] or title
    SubElement(tag, f"{{{VIDEO_NAMESPACE}}}title").text = title
    SubElement(tag, f"{{{VIDEO_NAMESPACE}}}description").text = description
    SubElement(tag, f"{{{VIDEO_NAMESPACE}}}content_loc").text = preview_url
    duration = video.duracion_segundos or video.duracion_original_segundos
    if duration and duration > 0:
        SubElement(tag, f"{{{VIDEO_NAMESPACE}}}duration").text = str(int(duration))
    if video.fecha_publicacion:
        SubElement(tag, f"{{{VIDEO_NAMESPACE}}}publication_date").text = video.fecha_publicacion.isoformat()
    elif video.fecha_estreno:
        SubElement(tag, f"{{{VIDEO_NAMESPACE}}}publication_date").text = video.fecha_estreno.isoformat()
    SubElement(tag, f"{{{VIDEO_NAMESPACE}}}family_friendly").text = "no"
    SubElement(tag, f"{{{VIDEO_NAMESPACE}}}live").text = "no"


def _xml_bytes_response(payload):
    response = HttpResponse(payload, content_type="application/xml")
    response["Cache-Control"] = SITEMAP_CACHE_CONTROL
    return response


def _sitemap_cache_key(name, page=0):
    scope = hashlib.sha256(
        f"{settings.PUBLIC_BASE_URL}|{getattr(settings, 'PUBLIC_THUMBNAIL_BASE_URL', '')}|{getattr(settings, 'SEO_CATEGORY_MIN_INDEXABLE_VIDEOS', 2)}".encode()
    ).hexdigest()[:12]
    return f"sitemap:v1:{scope}:{name}:{page}"


def _cached_xml(name, page, builder):
    use_cache = not connection.in_atomic_block
    cache_key = _sitemap_cache_key(name, page) if use_cache else ""
    if use_cache:
        try:
            cached = cache.get(cache_key)
        except SITEMAP_CACHE_ERRORS:
            cached = None
        if isinstance(cached, str):
            return _xml_bytes_response(cached.encode("utf-8"))
    payload = tostring(builder(), encoding="utf-8", xml_declaration=True)
    if use_cache:
        try:
            # The production cache serializes values as JSON, which cannot hold bytes.
            cache.set(cache_key, payload.decode("utf-8"), SITEMAP_CACHE_TTL)
        except SITEMAP_CACHE_ERRORS:
            pass
    return _xml_bytes_response(payload)


def _s(tag):
    return f"{{{SITEMAP_NAMESPACE}}}{tag}"


def _localized_urlset_root(paginator, page, *, lastmod_getter=None):
    if not paginator.count:
        raise Http404
    try:
        items = list(paginator.page(page))
    except EmptyPage as exc:
        raise Http404 from exc

    languages = [code for code, _ in settings.PUBLIC_LANGUAGES]
    root = Element(_s("urlset"))
    entries = []
    for item in items:
        alternates = {}
        for code in languages:
            with override(code):
                alternates[code] = _public_url(item.get_absolute_url())
        lastmod = lastmod_getter(item) if lastmod_getter else ""
        entries.append((alternates, lastmod))

    for code in languages:
        for alternates, lastmod in entries:
            entry = SubElement(root, _s("url"))
            SubElement(entry, _s("loc")).text = alternates[code]
            if lastmod:
                SubElement(entry, _s("lastmod")).text = lastmod
            _add_hreflang(entry, alternates)
    return root


@require_safe
def sitemap_index(request):
    def build():
        root = Element(_s("sitemapindex"))
        for page in _video_paginator().page_range:
            entry = SubElement(root, _s("sitemap"))
            SubElement(entry, _s("loc")).text = _public_url(reverse("sitemap_videos", kwargs={"page": page}))
        for route_name, paginator in (
            ("sitemap_actors", _actor_paginator()),
            ("sitemap_categories", _category_paginator()),
            ("sitemap_studios", _studio_paginator()),
        ):
            if paginator.count:
                for page in paginator.page_range:
                    entry = SubElement(root, _s("sitemap"))
                    SubElement(entry, _s("loc")).text = _public_url(reverse(route_name, kwargs={"page": page}))
        return root

    return _cached_xml("index", 0, build)


@require_safe
def sitemap_videos(request, page):
    def build():
        try:
            video_page = list(_video_paginator().page(page))
        except EmptyPage as exc:
            raise Http404 from exc

        languages = [code for code, _ in settings.PUBLIC_LANGUAGES]
        public_cdn_enabled = bool(getattr(settings, "PUBLIC_THUMBNAIL_BASE_URL", ""))
        root = Element(_s("urlset"))

        static_routes = []
        if page == 1:
            for route_name in DIRECTORY_SITEMAP_ROUTES:
                alternates = {}
                for code in languages:
                    with override(code):
                        alternates[code] = _public_url(reverse(route_name))
                static_routes.append(alternates)

        video_alternates = []
        for video in video_page:
            alternates = {}
            for code in languages:
                with override(code):
                    alternates[code] = _public_url(video.get_absolute_url())
            lastmod = ""
            if video.fecha_publicacion:
                lastmod = video.fecha_publicacion.date().isoformat()
            elif video.fecha_estreno:
                lastmod = video.fecha_estreno.isoformat()
            thumbnail_url = public_thumbnail_url(video) if public_cdn_enabled else ""
            preview_url = public_preview_url(video) if public_cdn_enabled else ""
            video_alternates.append((video, alternates, lastmod, thumbnail_url, preview_url))

        for code in languages:
            for alternates in static_routes:
                entry = SubElement(root, _s("url"))
                SubElement(entry, _s("loc")).text = alternates[code]
                _add_hreflang(entry, alternates)
            for video, alternates, lastmod, thumbnail_url, preview_url in video_alternates:
                entry = SubElement(root, _s("url"))
                SubElement(entry, _s("loc")).text = alternates[code]
                if lastmod:
                    SubElement(entry, _s("lastmod")).text = lastmod
                _add_hreflang(entry, alternates)
                if thumbnail_url and preview_url:
                    _add_video_metadata(entry, video, thumbnail_url, preview_url, code)

        return root

    return _cached_xml("videos", page, build)


@require_safe
def sitemap_actors(request, page):
    return _cached_xml(
        "actors",
        page,
        lambda: _localized_urlset_root(
            _actor_paginator(),
            page,
            lastmod_getter=lambda actor: actor.actualizado_en.date().isoformat() if actor.actualizado_en else "",
        ),
    )


@require_safe
def sitemap_categories(request, page):
    return _cached_xml("categories", page, lambda: _localized_urlset_root(_category_paginator(), page))


@require_safe
def sitemap_studios(request, page):
    return _cached_xml("studios", page, lambda: _localized_urlset_root(_studio_paginator(), page))


@require_safe
def sitemap_positions(request, page):
    response = HttpResponse("Gone", status=410, content_type="text/plain; charset=utf-8")
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Cache-Control"] = "public, max-age=86400"
    return response


@require_safe
def robots_txt(request):
    sitemap_url = _public_url(reverse("sitemap_index"))
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin/",
        "Disallow: /api/",
        "Disallow: /healthz/",
        "Disallow: /ads/",
        "Disallow: /en/ads/",
        "Disallow: /es/ads/",
        "Disallow: /redirect/",
        "Disallow: /en/redirect/",
        "Disallow: /es/redirect/",
        "Disallow: /en/accounts/",
        "Disallow: /es/accounts/",
        "Disallow: /en/register/",
        "Disallow: /es/register/",
        "Disallow: /en/recover_password/",
        "Disallow: /es/recover_password/",
        "Disallow: /en/logout/",
        "Disallow: /es/logout/",
        "Disallow: /preferencias/",
        "Disallow: /en/preferencias/",
        "Disallow: /es/preferencias/",
        "Disallow: /*?search=",
        "Disallow: /*&search=",
        "Disallow: /en/search/",
        "Disallow: /es/search/",
        f"Sitemap: {sitemap_url}",
    ]
    response = HttpResponse(
        "\n".join(lines) + "\n",
        content_type="text/plain; charset=utf-8",
    )
    response["Cache-Control"] = SITEMAP_CACHE_CONTROL
    return response
