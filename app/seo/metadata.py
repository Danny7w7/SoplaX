"""One resolver for public HTML, reports and unsaved Studio previews."""
import logging
from dataclasses import dataclass, field
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import DatabaseError, connection
from django.templatetags.static import static
from django.urls import translate_url
from django.utils.translation import get_language, gettext as _, override as use_language
from redis.exceptions import RedisError

from app.models import SEOOverride, SEOSettings, SEOTemplate
from .rules import PAGINATED_TYPES, TEXT_FIELDS, PageType, plain, substitute, validate_pattern, validate_social_image


logger = logging.getLogger(__name__)
EPOCH_KEY = "seo:v1:epoch"
TTL = 120
CACHE_ERRORS = (RedisError, OSError, ValueError)
ORIGIN_LABELS = {"custom": "Personalizado", "template": "Plantilla", "global": "Configuración global", "default": "Valor predeterminado"}
FIELD_LABELS = {"title": "Título", "description": "Descripción", "og_title": "Título Open Graph", "og_description": "Descripción Open Graph",
                "twitter_title": "Título Twitter Card", "twitter_description": "Descripción Twitter Card", "social_image": "Imagen social"}


def invalidate():
    try:
        cache.set(EPOCH_KEY, uuid4().hex, timeout=None)
    except CACHE_ERRORS:
        logger.warning("No se pudo invalidar la caché SEO; se utilizará su TTL de seguridad.")


def cache_epoch():
    try:
        return cache.get_or_set(EPOCH_KEY, uuid4().hex, timeout=None)
    except CACHE_ERRORS:
        return None


def snapshot(instance):
    names = [f.name for f in instance._meta.fields if f.name not in {"id", "video", "updated_at", "updated_by", "created_at", "revision"}]
    return {name: getattr(instance, name) for name in names}


def load_bundle():
    # Never publish uncommitted configuration into Redis (also avoids stale reads in a transaction).
    epoch = None if connection.in_atomic_block else cache_epoch()
    key = f"seo:v1:bundle:{epoch}"
    if epoch:
        try:
            found = cache.get(key)
            if found is not None:
                return found
        except CACHE_ERRORS:
            epoch = None
    try:
        config = SEOSettings.objects.first()
        bundle = {
            "settings": snapshot(config) if config else {},
            "templates": {item.page_type: snapshot(item) for item in SEOTemplate.objects.filter(active=True)},
            "pages": {item.page_key: {**snapshot(item), "_pk": item.pk} for item in SEOOverride.objects.filter(video__isnull=True, active=True)},
        }
    except DatabaseError:
        logger.warning("Configuración SEO no disponible; se usan valores predeterminados.")
        return {"settings": {}, "templates": {}, "pages": {}}
    if epoch:
        try:
            cache.set(key, bundle, TTL)
        except CACHE_ERRORS:
            pass
    return bundle


@dataclass(frozen=True)
class SEOContext:
    page_type: str
    title: str = ""
    description: str = ""
    page_name: str = ""
    page_number: int = 1
    canonical: str = ""
    public_url: str = ""
    robots: str = ""
    page_key: str = ""
    language: str = ""
    og_type: str = ""
    # Título por defecto sin la marca (ya traducido); sustituye a «{titulo} Free HD Porn Videos» en los hubs.
    default_title: str = ""


OG_LOCALE_BY_LANGUAGE = {
    "en": ("en_US", ("en_GB", "es_ES")),
    "es": ("es_ES", ("en_US", "en_GB")),
}


@dataclass
class Metadata:
    values: dict
    origins: dict
    canonical: str
    public_url: str
    robots: str
    language: str
    og_enabled: bool
    twitter_enabled: bool
    warnings: list = field(default_factory=list)
    brand: str = "SoplaX"
    og_type: str = "website"

    @property
    def locale(self):
        from django.utils.translation import to_locale
        if "-" in self.language or "_" in self.language:
            return to_locale(self.language)
        base = (self.language or "").split("-", 1)[0].lower()
        return OG_LOCALE_BY_LANGUAGE.get(base, ("", ()))[0]

    @property
    def alternate_locales(self):
        primary = self.locale
        base = (self.language or "").split("-", 1)[0].lower()
        alternates = OG_LOCALE_BY_LANGUAGE.get(base, ("", ()))[1]
        return tuple(item for item in alternates if item and item != primary)

    def __getattr__(self, name):
        try:
            return self.values[name]
        except KeyError:
            raise AttributeError(name) from None

    def preview(self):
        return {
            "values": self.values, "origins": {key: ORIGIN_LABELS[value] for key, value in self.origins.items()},
            "counts": {key: len(value) for key, value in self.values.items() if key in TEXT_FIELDS},
            "url": self.public_url, "warnings": self.warnings,
            "fields": [{"name": key, "label": FIELD_LABELS[key], "value": value, "origin": ORIGIN_LABELS[self.origins[key]],
                        "count": len(value) if key in TEXT_FIELDS else None} for key, value in self.values.items()],
        }


def resolve(context, *, video=None, override=None, bundle=None):
    bundle = load_bundle() if bundle is None else bundle
    config = bundle.get("settings", {})
    template = bundle.get("templates", {}).get(context.page_type, {})
    if override is None and video is not None:
        try:
            override = video.seo_override
        except ObjectDoesNotExist:
            pass
    custom = snapshot(override) if isinstance(override, SEOOverride) else override
    if custom is None:
        custom = bundle.get("pages", {}).get(context.page_key, {})
    if not custom.get("active", False):
        custom = {}
    brand = plain(config.get("brand")) or "SoplaX"
    raw_configured_language = config.get("language_code", "en")
    configured_language = raw_configured_language or get_language() or settings.LANGUAGE_CODE
    configured_base = configured_language.split("-", 1)[0].lower()
    target_base = (context.language or configured_base).split("-", 1)[0].lower()
    use_base_fields = (not raw_configured_language) or (target_base == configured_base)
    language = configured_language if (not context.language or target_base == configured_base) else context.language
    with use_language(language):
        show_page_number = (
            context.page_type in {PageType.PAGINATED, PageType.CATALOG}
            or (context.page_type in PAGINATED_TYPES and context.page_number > 1)
        )
        variables = {
            "marca": brand, "titulo": plain(context.title), "descripcion": plain(context.description),
            "nombre_pagina": plain(context.page_name), "idioma": language,
            "numero_pagina": str(context.page_number) if show_page_number else "",
            "separador": plain(config.get("separator")) or "·",
        }
        default_home_tagline = _("Premium Porn Videos Completely Free in HD")
        default_hub_suffix = _("Free HD Porn Videos")
        default_page_label = _("Page %(page)s") % {"page": context.page_number} if context.page_number > 1 else ""
        default_description = _("Watch premium porn videos completely free in HD on SoplaX. Stream full-length XXX scenes, verified pornstars, and top studios updated daily with no signup.")
    values, origins = {}, {}

    def render_pattern(value, scope=None):
        try:
            validate_pattern(value, scope)
            return substitute(value, variables)
        except ValidationError:
            return ""

    for name in TEXT_FIELDS:
        candidates = []
        if target_base == "es":
            es_name = f"{name}_es"
            candidates.extend([
                (plain(custom.get(es_name)), "custom"),
                (render_pattern(template.get(es_name, ""), context.page_type), "template"),
            ])
            if name in {"title", "description"}:
                candidates.append((render_pattern(config.get(f"{name}_template_es", "")), "global"))
            candidates.append((plain(config.get(es_name)), "global"))
        if use_base_fields:
            candidates.extend([
                (plain(custom.get(name)), "custom"),
                (render_pattern(template.get(name, ""), context.page_type), "template"),
            ])
            if name in {"title", "description"}:
                candidates.append((render_pattern(config.get(f"{name}_template", "")), "global"))
            candidates.append((plain(config.get(name)), "global"))
        if name == "title":
            if context.page_type == PageType.HOME:
                fallback = substitute("{{marca}} {{separador}} " + default_home_tagline, variables) or brand
            elif context.page_type in {PageType.CATEGORY, PageType.STUDIO, PageType.ACTOR, PageType.POSITION} and variables["titulo"]:
                head = plain(context.default_title).replace("{", "").replace("}", "") or "{{titulo}} " + default_hub_suffix
                pattern = (
                    head + " {{separador}} " + default_page_label + " {{separador}} {{marca}}"
                    if default_page_label
                    else head + " {{separador}} {{marca}}"
                )
                fallback = substitute(pattern, variables) or brand
            else:
                fallback = substitute("{{titulo}} {{separador}} {{marca}}", variables) or brand
            candidates.append((fallback, "default"))
        elif name == "description":
            candidates.append((variables["descripcion"] or default_description, "default"))
        else:
            base = "title" if name.endswith("title") else "description"
            candidates.append((values[base], origins[base]))
        values[name], origins[name] = next((value, origin) for value, origin in candidates if value)

    values["social_image"], origins["social_image"] = "", "default"
    for data, origin in ((custom, "custom"), (config, "global")):
        image = data.get("social_image", "")
        try:
            validate_social_image(image)
            if image and data.get("image_approved"):
                values["social_image"], origins["social_image"] = image, origin
                break
        except ValidationError:
            pass
    if not values["social_image"]:
        values["social_image"] = f"{settings.PUBLIC_BASE_URL}{static('images/soplax-logo.webp')}"
    warnings = []
    for name in ("title", "description"):
        size = len(values[name])
        if not size:
            warnings.append(f"{FIELD_LABELS[name]}: falta un valor resuelto.")
        elif (name == "title" and (size < 15 or size > 80)) or (name == "description" and (size < 50 or size > 200)):
            warnings.append(f"{FIELD_LABELS[name]}: {size} caracteres. Revisa su claridad; la longitud es orientativa.")
    if context.page_type == PageType.VIDEO and not plain(context.description):
        warnings.append("El video no tiene descripción de origen; se muestra una descripción heredada.")
    # Canonical is supplied by the existing view. There is no admin-editable canonical field.
    public = settings.PUBLIC_BASE_URL
    canonical = context.canonical if context.canonical.startswith(public + "/") else ""
    url = context.public_url if context.public_url.startswith(public + "/") else canonical
    public_language = language.split("-", 1)[0].lower()
    if not context.language and public_language in dict(settings.PUBLIC_LANGUAGES):
        # Studio previews and reports open the locale where the configured copy appears.
        canonical = translate_url(canonical, public_language) if canonical else ""
        url = translate_url(url, public_language) if url else ""
    og_type = context.og_type or ("video.other" if context.page_type == PageType.VIDEO else "website")
    return Metadata(values, origins, canonical, url, context.robots, language,
                    bool(config.get("og_enabled", True)), bool(config.get("twitter_enabled", True)),
                    warnings, brand=brand, og_type=og_type)
