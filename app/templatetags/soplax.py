from urllib.parse import urlsplit

from django import template
from django.conf import settings
from django.urls import reverse
from django.utils.formats import get_format
from django.utils.translation import gettext as _, override

from app.pagination import pagination_items, url_for_page
from app.reproducciones import visitas_publicas_video


register = template.Library()


@register.simple_tag(takes_context=True)
def pager(context, page, sample_url=""):
    """Números de página y flechas; sin URL de muestra usa la petición actual."""
    if not sample_url:
        sample_url = context["request"].get_full_path()
    items = pagination_items(page, sample_url)
    return {
        "items": items,
        "previous_url": url_for_page(sample_url, page.previous_page_number()) if page.has_previous() else "",
        "next_url": url_for_page(sample_url, page.next_page_number()) if page.has_next() else "",
    }


@register.simple_tag(takes_context=True)
def language_links(context):
    request = context.get("request")
    match = getattr(request, "resolver_match", None)
    language = getattr(request, "LANGUAGE_CODE", "")
    if not match or not match.url_name or not request.path_info.startswith(f"/{language}/"):
        return []

    route, kwargs = match.view_name, match.kwargs
    if route == "password_reset_confirm" and kwargs["token"] != match.func.view_class.reset_url_token:
        # A recovery token should never be written into the language switcher.
        route, kwargs = "recover", {}
    canonical = context.get("canonical_url") or getattr(context.get("seo"), "canonical", "")
    canonical_query = urlsplit(canonical).query
    canonical_suffix = f"?{canonical_query}" if canonical_query else ""
    query = request.GET.urlencode()
    links = []
    for code, name in settings.PUBLIC_LANGUAGES:
        with override(code):
            path = reverse(route, kwargs=kwargs)
        links.append({
            "code": code,
            "name": name,
            "current": code == language,
            "url": f"{path}?{query}" if query else path,
            "canonical": f"{settings.PUBLIC_BASE_URL}{path}{canonical_suffix}" if canonical else "",
        })
    return links


@register.filter
def vistas(value):
    """Formatea un contador de visitas de forma compacta: «12,4 k vistas»."""
    return _contador_compacto(value, "vista", "vistas")


@register.filter
def reproducciones(value):
    return _contador_compacto(value, _("view"), _("views"), get_format("DECIMAL_SEPARATOR"))


@register.filter
def vistas_publicas(video):
    return reproducciones(visitas_publicas_video(video))


def _contador_compacto(value, singular, plural, decimal_separator=","):
    try:
        count = int(value)
    except (TypeError, ValueError):
        return ""
    if count < 1000:
        return f"1 {singular}" if count == 1 else f"{count} {plural}"
    number, suffix = round(count / 1000, 1), "k"
    if number >= 1000:
        number, suffix = round(count / 1_000_000, 1), "M"
    text = f"{number:.1f}".removesuffix(".0").replace(".", decimal_separator)
    return f"{text} {suffix} {plural}"


@register.filter
def duracion_video(value):
    """Formatea los segundos guardados de un video como M:SS o H:MM:SS."""
    minutes, seconds = divmod(value, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"
