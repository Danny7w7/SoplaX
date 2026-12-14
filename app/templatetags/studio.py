from django import template
from django.urls import reverse

from app.models import DerechosVideo, EstadoRevision, Estudio, MarcadorVideo, RecursoMetadato, Videos
from app.studio import CATALOG_KINDS, has_model_perm
from app.studio_ops import has_advanced_access


register = template.Library()


def active_section(request):
    match = getattr(request, "resolver_match", None)
    if match is None:
        return ""
    name = match.url_name or ""
    if name.startswith("studio_seo"):
        return "seo"
    if name.startswith("video_manager"):
        return "videos"
    if name.startswith("studio_rights"):
        return "derechos"
    if name.startswith("studio_resource"):
        return "recursos"
    if name.startswith("studio_marker"):
        return "marcadores"
    if name.startswith("studio_studio"):
        return "estudios"
    if name.startswith("studio_actor"):
        return "actores"
    if name.startswith("studio_catalog"):
        return match.kwargs.get("kind", "")
    if name.startswith("studio_user"):
        return "usuarios"
    if name.startswith("studio_role"):
        return "roles"
    if name.startswith("studio_api"):
        return "api"
    if name.startswith("studio_performance"):
        return "rendimiento"
    if name == "studio_advanced":
        return "avanzado"
    return "resumen" if name == "studio_dashboard" else ""


@register.inclusion_tag("studio/partials/nav.html", takes_context=True)
def studio_nav(context):
    request = context["request"]
    user = request.user
    groups = [{"label": "General", "items": [("resumen", "Resumen", reverse("studio_dashboard"), "dashboard", 0)]}]
    if has_model_perm(user, "view", Videos):
        groups[0]["items"].append(("rendimiento", "Rendimiento", reverse("studio_performance"), "chart", 0))

    content = []
    if has_model_perm(user, "view", Videos):
        content.append(("videos", "Videos", reverse("video_manager"), "video", 0))
    elif has_model_perm(user, "add", Videos):
        content.append(("videos", "Subir video", reverse("video_manager_add"), "video", 0))
    if has_model_perm(user, "view", DerechosVideo):
        pending = DerechosVideo.objects.filter(estado=EstadoRevision.PENDIENTE).count()
        content.append(("derechos", "Publicación y derechos", reverse("studio_rights"), "check", pending))
    if has_model_perm(user, "view", RecursoMetadato):
        pending = RecursoMetadato.objects.filter(estado=EstadoRevision.PENDIENTE).count()
        content.append(("recursos", "Fotos y medios", reverse("studio_resources"), "image", pending))
    if has_model_perm(user, "view", MarcadorVideo):
        content.append(("marcadores", "Marcadores", reverse("studio_markers"), "clock", 0))
    if content:
        groups.append({"label": "Contenido", "items": content})

    icons = {"categorias": "tag", "actores": "star", "idiomas": "globe", "posturas": "layers"}
    catalog = []
    for kind in CATALOG_KINDS.values():
        if has_model_perm(user, "view", kind.model):
            catalog.append((kind.slug, kind.plural, reverse("studio_catalog", kwargs={"kind": kind.slug}), icons[kind.slug], 0))
        if kind.slug == "actores" and has_model_perm(user, "view", Estudio):
            catalog.append(("estudios", "Estudios", reverse("studio_studios"), "building", 0))
    if catalog:
        groups.append({"label": "Clasificación", "items": catalog})

    if user.is_active and user.is_staff and user.has_perm("app.view_seo"):
        groups.append({"label": "Publicación", "items": [
            ("seo", "SEO y metadatos", reverse("studio_seo_dashboard"), "globe", 0),
        ]})

    system = []
    if user.is_superuser:
        system.append(("usuarios", "Usuarios", reverse("studio_users"), "users", 0))
        system.append(("roles", "Roles y permisos", reverse("studio_roles"), "shield", 0))
        system.append(("api", "API de carga", reverse("studio_api_credentials"), "key", 0))
    if has_advanced_access(user):
        system.append(("avanzado", "Avanzado", reverse("studio_advanced"), "sliders", 0))
    if system:
        groups.append({"label": "Equipo y sistema", "items": system})

    return {"groups": groups, "active": active_section(request), "user": user}


@register.inclusion_tag("studio/partials/icon.html")
def studio_icon(name):
    return {"name": name}


@register.filter
def miles(value):
    """Cifra con punto de miles: 12345 → «12.345»."""
    try:
        return f"{int(value):,}".replace(",", ".")
    except (TypeError, ValueError):
        return value
