"""The complete, deliberately small metadata language. No template engine or eval."""
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import TextChoices
from django.utils.html import strip_tags


class PageType(TextChoices):
    HOME = "home", "Página principal"
    VIDEO = "video", "Video individual"
    CATEGORY = "category", "Categoría"
    ACTOR = "actor", "Perfil de actor"
    STUDIO = "studio", "Estudio"
    POSITION = "position", "Posición"
    CATALOG = "catalog", "Catálogo y búsquedas"
    PAGINATED = "paginated", "Página paginada"
    INSTITUTIONAL = "institutional", "Página institucional"
    PUBLIC = "public", "Otra página pública"


TEXT_FIELDS = ("title", "description", "og_title", "og_description", "twitter_title", "twitter_description")
ES_TEXT_FIELDS = tuple(f"{name}_es" for name in TEXT_FIELDS)
ALL_TEXT_FIELDS = (*TEXT_FIELDS, *ES_TEXT_FIELDS)
META_FIELDS = (*ALL_TEXT_FIELDS, "social_image", "image_approved")
PAGE_REGISTRY = {
    "home": ("Inicio", "home", PageType.HOME),
    "popular": ("Videos populares", "popular_videos", PageType.CATALOG),
    "latest": ("Videos recientes", "latest_videos", PageType.CATALOG),
    "categories": ("Categorías", "categories_index", PageType.CATALOG),
    "actors": ("Actores", "actors_index", PageType.CATALOG),
    "studios": ("Estudios", "studios_index", PageType.CATALOG),
    "privacy": ("Privacidad y cookies", "privacy", PageType.INSTITUTIONAL),
}
PAGINATED_TYPES = (
    PageType.PAGINATED,
    PageType.CATALOG,
    PageType.CATEGORY,
    PageType.ACTOR,
    PageType.STUDIO,
    PageType.POSITION,
)
VARIABLES = {
    "marca": ("Nombre público de la marca", "SoplaX", tuple(PageType.values)),
    "titulo": ("Título del contenido o de la página", "Título del video", tuple(PageType.values)),
    "descripcion": ("Descripción del contenido o de la página", "Descripción del contenido", tuple(PageType.values)),
    "nombre_pagina": ("Nombre de la página", "Catálogo", tuple(PageType.values)),
    "idioma": ("Idioma de los metadatos", "en", tuple(PageType.values)),
    "numero_pagina": ("Número de página", "2", PAGINATED_TYPES),
    "separador": ("Separador configurado", "·", tuple(PageType.values)),
}
TOKEN = re.compile(r"{{\s*([a-z_]+)\s*}}", re.ASCII)
UNSAFE = re.compile(r"[<>\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|(?:javascript|vbscript|data)\s*:", re.I)


def validate_text(value):
    if UNSAFE.search(value or "") or re.search(r"(?:x-amz-|awsaccesskeyid|(?:token|password|secret|authorization)\s*[:=])", value or "", re.I):
        raise ValidationError("Usa texto sin HTML, código ni direcciones ejecutables.")


def validate_pattern(value, page_type=None):
    validate_text(value)
    allowed = {key for key, (_, _, types) in VARIABLES.items() if page_type is None or page_type in types}
    names = TOKEN.findall(value or "")
    if set(names) - allowed:
        raise ValidationError("Variables no disponibles: %(names)s.", params={"names": ", ".join(sorted(set(names) - allowed))})
    rest = TOKEN.sub("", value or "")
    if any(char in rest for char in "{}"):
        raise ValidationError("Solo se permite la sintaxis {{variable}}; no se admiten expresiones ni etiquetas.")


METADATA_DUMP_RE = re.compile(
    r"\s*(?:\|\s*)?Estudio:\s*[^|]+(?:\|\s*(?:Intérpretes|Estreno|Etiquetas):.*)?$",
    re.IGNORECASE,
)


def plain(value):
    """Stored source descriptions may predate the SEO editor. Never trust them as HTML."""
    return " ".join(strip_tags(str(value or "")).split())


def summarize_meta_description(value, *, max_length=158):
    """Trim long source descriptions/bios cleanly to a search-snippet length."""
    text = plain(value)
    if not text:
        return ""
    stripped = METADATA_DUMP_RE.sub("", text).strip(" |·-")
    if stripped:
        text = stripped
    if len(text) <= max_length:
        return text
    window = text[:max_length]
    sentence_end = max(window.rfind(". "), window.rfind("! "), window.rfind("? "))
    if sentence_end >= int(max_length * 0.55):
        return window[: sentence_end + 1].strip()
    cut = text[: max_length - 1].rsplit(" ", 1)[0].rstrip(" ,;:-—–|")
    if not cut:
        cut = text[: max_length - 1]
    return f"{cut}…"


def substitute(pattern, values):
    # Split on the configured separator before substitution, so empty segments disappear.
    separator = values.get("separador", "·") or "·"
    segments = re.split(r"\s*{{\s*separador\s*}}\s*", pattern or "")
    result = []
    for segment in segments:
        names = TOKEN.findall(segment)
        if names and not any(plain(values.get(name, "")) for name in names):
            continue
        rendered = plain(TOKEN.sub(lambda match: plain(values.get(match[1], "")), segment))
        if rendered:
            result.append(rendered)
    output = f" {separator} ".join(result).strip()
    delimiters = tuple(dict.fromkeys((separator, "·", "|", "–", "—", "-")))
    if any(not plain(values.get(name, "")) for name in TOKEN.findall(pattern or "")):
        edges = "|".join(re.escape(item) for item in delimiters)
        output = re.sub(rf"^(?:(?:{edges})\s*)+|(?:\s*(?:{edges}))+$", "", output).strip()
    for item in delimiters:
        delimiter = re.escape(item)
        output = re.sub(rf"\s+{delimiter}(?:\s+{delimiter})+\s+", f" {item} ", output)
    return output


def validate_social_image(value):
    if not value:
        return
    parsed, public = urlsplit(value), urlsplit(settings.PUBLIC_BASE_URL)
    if (parsed.scheme != public.scheme or parsed.netloc != public.netloc or parsed.username or
            parsed.query or parsed.fragment or "\\" in value or "%" in parsed.path or
            any(part in {".", ".."} for part in parsed.path.split("/")) or
            not parsed.path.startswith(("/static/images/", "/media/seo/")) or
            not parsed.path.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))):
        raise ValidationError("Usa una imagen PNG, JPEG o WebP del dominio público, en /static/images/ o /media/seo/, sin parámetros ni firma.")


def clean_metadata(instance, *, templates=False, page_type=None):
    errors = {}
    for field in ALL_TEXT_FIELDS:
        value = getattr(instance, field, "")
        try:
            if templates:
                validate_pattern(value, page_type)
            else:
                validate_text(value)
                if "{{" in value or "{%" in value:
                    raise ValidationError("Las personalizaciones usan texto final; las variables pertenecen a las plantillas.")
        except ValidationError as error:
            errors[field] = error.messages
    if hasattr(instance, "social_image"):
        try:
            validate_social_image(instance.social_image)
            if instance.social_image and not instance.image_approved:
                raise ValidationError("Confirma que la imagen es de marca, está autorizada y no es explícita.")
        except ValidationError as error:
            errors["social_image"] = error.messages
    if errors:
        raise ValidationError(errors)


PERMISSIONS = (
    ("view_seo", "Consultar SEO y metadatos"),
    ("configure_seo", "Modificar configuración SEO global"),
    ("manage_seo_templates", "Administrar plantillas SEO"),
    ("personalize_seo", "Personalizar metadatos individuales"),
    ("bulk_seo", "Restaurar herencia y exportar reportes SEO"),
    ("view_seo_history", "Consultar historial SEO"),
    ("restore_seo", "Restaurar versiones SEO"),
)
