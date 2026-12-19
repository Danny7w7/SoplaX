"""Safe JSON-LD structured data builders for public SoplaX pages."""
import json
from urllib.parse import quote

from django.conf import settings
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _

from app.models import EstadoRevision
from app.reproducciones import visitas_publicas_video
from .rules import plain


JSON_SCRIPT_ESCAPES = {
    ord(">"): "\\u003E",
    ord("<"): "\\u003C",
    ord("&"): "\\u0026",
    ord("\u2028"): "\\u2028",
    ord("\u2029"): "\\u2029",
}


def serialize_json_ld(payload):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return mark_safe(raw.translate(JSON_SCRIPT_ESCAPES))


def _public_asset_url(video, field_name):
    base = getattr(settings, "PUBLIC_THUMBNAIL_BASE_URL", "")
    name = getattr(getattr(video, field_name, None), "name", "")
    if not base or not name:
        return ""
    return f"{base}/{quote(name.lstrip('/'), safe='/')}"


def public_thumbnail_url(video):
    """Return a non-expiring CDN thumbnail URL only when explicitly configured."""
    return _public_asset_url(video, "miniatura")


def public_preview_url(video):
    """Return a non-expiring CDN short preview clip URL only when explicitly configured."""
    return _public_asset_url(video, "preview")


def iso_duration(seconds):
    if not seconds or seconds <= 0:
        return ""
    hours, remainder = divmod(int(seconds), 3600)
    minutes, secs = divmod(remainder, 60)
    parts = ["PT"]
    if hours:
        parts.append(f"{hours}H")
    if minutes:
        parts.append(f"{minutes}M")
    if secs or (not hours and not minutes):
        parts.append(f"{secs}S")
    return "".join(parts)


def breadcrumb_schema(items):
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": index,
                "name": name,
                "item": url,
            }
            for index, (name, url) in enumerate(items, start=1)
        ],
    }


def home_structured_data(seo, *, language):
    home_url = f"{settings.PUBLIC_BASE_URL}{reverse('home')}"
    website = {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": seo.brand,
        "url": home_url,
        "inLanguage": language,
        "potentialAction": {
            "@type": "SearchAction",
            "target": {
                "@type": "EntryPoint",
                "urlTemplate": f"{home_url}?search={{search_term_string}}",
            },
            "query-input": "required name=search_term_string",
        },
    }
    organization = {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": seo.brand,
        "url": settings.PUBLIC_BASE_URL,
        "logo": seo.social_image,
    }
    return [serialize_json_ld(website), serialize_json_ld(organization)]


def video_structured_data(video, seo, *, canonical_url, language, main_category=None):
    home_url = f"{settings.PUBLIC_BASE_URL}{reverse('home')}"
    thumbnail = public_thumbnail_url(video) or seo.social_image
    video_object = {
        "@context": "https://schema.org",
        "@type": "VideoObject",
        "name": plain(video.titulo_en(language)),
        "description": plain(video.descripcion_en(language)) or seo.description,
        "url": canonical_url,
        "inLanguage": language,
        "isFamilyFriendly": False,
        "thumbnailUrl": [thumbnail],
        "interactionStatistic": {
            "@type": "InteractionCounter",
            "interactionType": {"@type": "WatchAction"},
            "userInteractionCount": int(visitas_publicas_video(video)),
        },
        "publisher": {
            "@type": "Organization",
            "name": seo.brand,
            "logo": {
                "@type": "ImageObject",
                "url": seo.social_image,
            },
        },
    }
    if video.fecha_publicacion:
        video_object["uploadDate"] = video.fecha_publicacion.isoformat()
    elif video.fecha_estreno:
        video_object["uploadDate"] = video.fecha_estreno.isoformat()

    duration = iso_duration(video.duracion_segundos or video.duracion_original_segundos)
    if duration:
        video_object["duration"] = duration

    preview_url = public_preview_url(video)
    if preview_url:
        video_object["contentUrl"] = preview_url

    actors = []
    for actor in video.actores.all():
        entry = {"@type": "Person", "name": actor.nombre}
        if actor.estado == EstadoRevision.APROBADO:
            entry["url"] = f"{settings.PUBLIC_BASE_URL}{actor.get_absolute_url()}"
        actors.append(entry)
    if actors:
        video_object["actor"] = actors

    keywords = [item.nombre_en(language) for item in video.categorias.all()]
    if keywords:
        video_object["keywords"] = ", ".join(dict.fromkeys(keywords))

    categories = list(video.categorias.all())
    if categories:
        first_category = main_category or categories[0]
        crumbs = [
            (_("Home"), home_url),
            (_("Categories"), f"{settings.PUBLIC_BASE_URL}{reverse('categories_index')}"),
            (plain(first_category.nombre_en(language)), f"{settings.PUBLIC_BASE_URL}{first_category.get_absolute_url()}"),
            (plain(video.titulo_en(language)), canonical_url),
        ]
    else:
        crumbs = [(_("Home"), home_url), (plain(video.titulo_en(language)), canonical_url)]
    breadcrumbs = breadcrumb_schema(crumbs)
    return [serialize_json_ld(video_object), serialize_json_ld(breadcrumbs)]


def actor_structured_data(actor, seo, *, canonical_url, aliases=()):
    home_url = f"{settings.PUBLIC_BASE_URL}{reverse('home')}"
    actors_url = f"{settings.PUBLIC_BASE_URL}{reverse('actors_index')}"
    person = {
        "@context": "https://schema.org",
        "@type": "Person",
        "name": plain(actor.nombre),
        "url": canonical_url,
        "description": plain(actor.biografia_en(seo.language)) or seo.description,
    }
    if aliases:
        person["alternateName"] = list(aliases)
    breadcrumbs = breadcrumb_schema([(_("Home"), home_url), (_("Performers"), actors_url), (plain(actor.nombre), canonical_url)])
    return [serialize_json_ld(person), serialize_json_ld(breadcrumbs)]


def collection_structured_data(title, description, *, canonical_url, language, breadcrumbs, items=()):
    collection = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": plain(title),
        "description": plain(description),
        "url": canonical_url,
        "inLanguage": language,
    }
    if items:
        collection["mainEntity"] = {
            "@type": "ItemList",
            "numberOfItems": len(items),
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": index,
                    "name": plain(name),
                    "url": url,
                }
                for index, (name, url) in enumerate(items, start=1)
            ],
        }
    return [serialize_json_ld(collection), serialize_json_ld(breadcrumb_schema(breadcrumbs))]
