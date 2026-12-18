"""SoplaX Studio: panel de administración propio (resumen, clasificación, usuarios y roles)."""
import logging
import operator
from dataclasses import dataclass
from datetime import timedelta
from functools import reduce, wraps
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.core.validators import MaxLengthValidator
from django.db import DatabaseError, transaction
from django.db.models import Count, Min, Q, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from .category_covers import (
    CategoryCoverError, alias_candidates, approved_marker_titles, category_aliases, category_cover_status,
    copy_video_thumbnail, discard_cover_file, marker_keys, marker_moments, queue_video_cover_frames,
    studio_category_covers,
)
from .forms import AccountSetPasswordForm
from .metadata_models import nombre_normalizado
from .models import (
    Actor, AliasActor, Categoria, DerechosVideo, EstadoRevision, Estudio, HuellaVideo, Idioma, MarcadorVideo,
    PortadaCategoria, Postura, RecursoMetadato, ReferenciaMetadatos, ReproduccionesDiarias, Usuario, Videos,
    normalize_account_email,
)
from .seo.rules import PERMISSIONS as SEO_PERMISSIONS


logger = logging.getLogger(__name__)
PAGE_SIZE = 25
MAX_BULK_NAMES = 200


# ---------------------------------------------------------------------------
# Acceso
# ---------------------------------------------------------------------------

def is_studio_user(user):
    return user.is_authenticated and user.is_active and user.is_staff


def has_model_perm(user, action, model):
    """Permiso de modelo de Django; «ver» también se concede a quien puede editar."""
    if not is_studio_user(user):
        return False
    if user.is_superuser:
        return True
    label = f"{model._meta.app_label}.%s_{model._meta.model_name}"
    if action == "view":
        return user.has_perm(label % "view") or user.has_perm(label % "change")
    return user.has_perm(label % action)


def studio_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not is_studio_user(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapped


def superuser_required(view):
    @wraps(view)
    @studio_required
    def wrapped(request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapped


def require_model_perm(user, action, model):
    if not has_model_perm(user, action, model):
        raise PermissionDenied


# ---------------------------------------------------------------------------
# Clasificación: categorías, actores, idiomas y posturas
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CatalogKind:
    slug: str
    model: type
    plural: str
    singular: str
    new_label: str
    description: str
    delete_effect: str


CATALOG_KINDS = {
    kind.slug: kind
    for kind in (
        CatalogKind(
            "categorias", Categoria, "Categorías", "categoría", "Nueva categoría",
            "Agrupan los videos por temática en el catálogo.",
            "Se quitará de {count} video{plural}; los videos no se eliminan.",
        ),
        CatalogKind(
            "actores", Actor, "Actores", "actor o actriz", "Nuevo actor o actriz",
            "Actrices y actores que aparecen en los videos.",
            "Se quitará de {count} video{plural}; los videos no se eliminan.",
        ),
        CatalogKind(
            "idiomas", Idioma, "Idiomas", "idioma", "Nuevo idioma",
            "Idioma principal de cada video.",
            "{count} video{plural} quedará{plural_verb} sin idioma; los videos no se eliminan.",
        ),
        CatalogKind(
            "posturas", Postura, "Posturas", "postura", "Nueva postura",
            "Posturas presentes en los videos.",
            "Se quitará de {count} video{plural}; los videos no se eliminan.",
        ),
    )
}


def get_catalog_kind(slug):
    try:
        return CATALOG_KINDS[slug]
    except KeyError:
        raise Http404("Esta sección del catálogo no existe.") from None


class CatalogNamesForm(forms.Form):
    nombres = forms.CharField(
        label="Nombres",
        max_length=MAX_BULK_NAMES * 101,
        widget=forms.Textarea(attrs={"class": "input", "rows": 8, "autocomplete": "off"}),
        help_text="Escribe uno por línea. Los que ya existan se omitirán.",
    )

    def clean_nombres(self):
        names, seen = [], set()
        for line in self.cleaned_data["nombres"].splitlines():
            name = " ".join(line.split())
            if not name or name.casefold() in seen:
                continue
            if len(name) > 100:
                raise forms.ValidationError(f"«{name[:40]}…» supera los 100 caracteres.")
            seen.add(name.casefold())
            names.append(name)
        if not names:
            raise forms.ValidationError("Escribe al menos un nombre.")
        if len(names) > MAX_BULK_NAMES:
            raise forms.ValidationError(f"Puedes agregar hasta {MAX_BULK_NAMES} nombres a la vez.")
        return names


class CatalogItemForm(forms.Form):
    nombre = forms.CharField(label="Nombre", max_length=100, widget=forms.TextInput(attrs={"autocomplete": "off"}))

    def __init__(self, *args, model, instance, **kwargs):
        initial = {"nombre": instance.nombre}
        if hasattr(instance, "slug"):
            initial["slug"] = instance.slug
        if hasattr(instance, "descripcion"):
            initial["descripcion"] = instance.descripcion
        if hasattr(instance, "nombre_es"):
            initial["nombre_es"] = instance.nombre_es
        if hasattr(instance, "descripcion_es"):
            initial["descripcion_es"] = instance.descripcion_es
        if hasattr(instance, "alias_marcadores"):
            initial["alias_marcadores"] = instance.alias_marcadores
        super().__init__(*args, initial=initial, **kwargs)
        self.model = model
        self.instance = instance
        if hasattr(instance, "slug"):
            self.fields["slug"] = forms.SlugField(
                label="Slug de URL",
                max_length=120,
                required=False,
                help_text="Se genera automáticamente si se deja vacío. Cambiarlo modifica la URL pública.",
                widget=forms.TextInput(attrs={"autocomplete": "off", "class": "input"}),
            )
        if hasattr(instance, "descripcion"):
            self.fields["descripcion"] = forms.CharField(
                label="Descripción SEO (opcional)",
                max_length=1000,
                required=False,
                help_text="Texto introductorio opcional para la página pública de la categoría.",
                widget=forms.Textarea(attrs={"rows": 3, "class": "input"}),
            )
        if hasattr(instance, "nombre_es"):
            self.fields["nombre_es"] = forms.CharField(
                label="Nombre en español (opcional)",
                max_length=100,
                required=False,
                help_text="Vacío, la página en español usa el nombre principal. No cambia la URL.",
                widget=forms.TextInput(attrs={"autocomplete": "off", "class": "input"}),
            )
        if hasattr(instance, "descripcion_es"):
            self.fields["descripcion_es"] = forms.CharField(
                label="Descripción SEO en español (opcional)",
                max_length=1000,
                required=False,
                widget=forms.Textarea(attrs={"rows": 3, "class": "input"}),
            )
        if hasattr(instance, "alias_marcadores"):
            self.fields["alias_marcadores"] = forms.CharField(
                label="Marcadores asociados (opcional)",
                max_length=500,
                required=False,
                help_text=(
                    "Títulos de marcadores separados por comas. Sus fotogramas ilustran la categoría en el "
                    "directorio. Los marcadores con el mismo nombre de la categoría se usan sin escribirlos."
                ),
                widget=forms.TextInput(attrs={"autocomplete": "off", "class": "input", "list": "marcadores-sugeridos"}),
            )

    def clean_nombre(self):
        name = " ".join(self.cleaned_data["nombre"].split())
        if not name:
            raise forms.ValidationError("Escribe un nombre.")
        if self.model.objects.filter(nombre__iexact=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Ya existe un elemento con este nombre.")
        return name

    def clean_alias_marcadores(self):
        value = ", ".join(category_aliases(self.cleaned_data.get("alias_marcadores")))
        if len(value) > 500:
            raise forms.ValidationError("Los marcadores asociados superan los 500 caracteres.")
        return value

    def clean_slug(self):
        slug = (self.cleaned_data.get("slug") or "").strip().lower()
        if slug and self.model.objects.filter(slug=slug).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Ya existe un elemento con este slug.")
        return slug


def category_cover_overview():
    """Estados de portada de las categorías con videos públicos y los totales de las alertas."""
    public_ids = Videos.objects.publicos().exclude(video="").values("pk")
    visible = list(Categoria.objects.filter(videos__in=public_ids).distinct())
    statuses = category_cover_status(visible)
    missing = [category.pk for category in visible if category.pk not in statuses]
    return statuses, {
        "pending": sum(1 for _verified, pending in statuses.values() if pending),
        "missing": len(missing),
        "missing_ids": missing,
    }


def create_catalog_items(model, names):
    """Crea los nombres que no existan (sin distinguir mayúsculas) y devuelve (creados, omitidos)."""
    matches = reduce(operator.or_, (Q(nombre__iexact=name) for name in names))
    existing = {name.casefold() for name in model.objects.filter(matches).values_list("nombre", flat=True)}
    created = [name for name in names if name.casefold() not in existing]
    skipped = [name for name in names if name.casefold() in existing]
    model.objects.bulk_create([model(nombre=name) for name in created])
    return created, skipped


def count_label(count, singular, plural):
    return f"{count} {singular if count == 1 else plural}"


@require_safe
@studio_required
def catalog_list(request, kind):
    kind = get_catalog_kind(kind)
    require_model_perm(request.user, "view", kind.model)
    query = " ".join(request.GET.get("q", "").split())[:100]
    order = request.GET.get("orden", "nombre")
    estado = request.GET.get("estado", "todos")
    items = kind.model.objects.annotate(total_videos=Count("videos", distinct=True))
    actor_states = ()
    publishable_basic = 0
    if kind.slug == "actores":
        actor_states = (
            ("todos", "Todos"),
            (EstadoRevision.PENDIENTE, "Pendientes"),
            (EstadoRevision.APROBADO, "Aprobados"),
            (EstadoRevision.RECHAZADO, "Rechazados"),
            (EstadoRevision.RETIRADO, "Retirados"),
        )
        valid_states = {key for key, _ in actor_states}
        if estado not in valid_states:
            estado = "todos"
        if estado != "todos":
            items = items.filter(estado=estado)
        items = items.annotate(total_recursos=Count("recursos_metadatos", distinct=True))
        if has_model_perm(request.user, "change", Actor):
            from django.db.models import Exists, OuterRef
            public_videos = Videos.objects.publicos().exclude(video="").filter(actores=OuterRef("pk"))
            publishable_basic = Actor.objects.filter(
                Exists(public_videos),
                estado=EstadoRevision.PENDIENTE,
                biografia="",
                inicio_carrera__isnull=True,
                fin_carrera__isnull=True,
            ).count()
    if query:
        items = items.filter(nombre__icontains=query)
    cover_alerts, cover_filter = None, ""
    if kind.model is Categoria:
        statuses, cover_alerts = category_cover_overview()
        cover_filter = request.GET.get("portadas", "")
        if cover_filter == "por-verificar":
            items = items.filter(pk__in=[pk for pk, (_v, pending) in statuses.items() if pending])
        elif cover_filter == "sin-portada":
            items = items.filter(pk__in=cover_alerts["missing_ids"])
        else:
            cover_filter = ""
    items = items.order_by("-total_videos", "nombre") if order == "videos" else items.order_by("nombre")
    page = Paginator(items, PAGE_SIZE).get_page(request.GET.get("page"))
    if cover_alerts is not None:
        for item in page.object_list:
            item.cover_status = statuses.get(item.pk)
    return render(
        request,
        "studio/catalog_list.html",
        {
            "kind": kind,
            "page": page,
            "items": page.object_list,
            "query": query,
            "order": "videos" if order == "videos" else "nombre",
            "estado": estado,
            "actor_states": actor_states,
            "publishable_basic": publishable_basic,
            "cover_alerts": cover_alerts,
            "cover_filter": cover_filter,
            "total": kind.model.objects.count(),
            "quick_form": CatalogNamesForm(),
            "can_add": has_model_perm(request.user, "add", kind.model),
            "can_change": has_model_perm(request.user, "change", kind.model),
            "can_delete": has_model_perm(request.user, "delete", kind.model),
        },
    )


@require_http_methods(["GET", "HEAD", "POST"])
@studio_required
def catalog_add(request, kind):
    kind = get_catalog_kind(kind)
    require_model_perm(request.user, "add", kind.model)
    form = CatalogNamesForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                created, skipped = create_catalog_items(kind.model, form.cleaned_data["nombres"])
        except DatabaseError:
            logger.exception("No se pudieron crear elementos de %s.", kind.slug)
            form.add_error(None, "No se pudo guardar. Vuelve a intentarlo.")
        else:
            if created:
                messages.success(request, f"Se agregaron {len(created)} a {kind.plural.lower()}: {', '.join(created)}.")
            if skipped:
                messages.warning(request, f"Ya existían y se omitieron: {', '.join(skipped)}.")
            return redirect("studio_catalog", kind=kind.slug)
    return render(request, "studio/catalog_form.html", {"kind": kind, "form": form, "item": None})


@require_http_methods(["GET", "HEAD", "POST"])
@studio_required
def catalog_edit(request, kind, pk):
    kind = get_catalog_kind(kind)
    require_model_perm(request.user, "change", kind.model)
    item = get_object_or_404(kind.model, pk=pk)
    form = CatalogItemForm(request.POST or None, model=kind.model, instance=item)
    if request.method == "POST" and form.is_valid():
        previous = item.nombre
        item.nombre = form.cleaned_data["nombre"]
        update_fields = ["nombre"]
        if "slug" in form.cleaned_data:
            item.slug = form.cleaned_data["slug"]
            update_fields.append("slug")
        for field in ("descripcion", "nombre_es", "descripcion_es"):
            if field in form.cleaned_data:
                setattr(item, field, " ".join(form.cleaned_data[field].split()) if field == "nombre_es" else form.cleaned_data[field].strip())
                update_fields.append(field)
        if "alias_marcadores" in form.cleaned_data:
            item.alias_marcadores = form.cleaned_data["alias_marcadores"]
            update_fields.append("alias_marcadores")
        try:
            item.save(update_fields=update_fields)
        except DatabaseError:
            logger.exception("No se pudo actualizar %s %s.", kind.slug, pk)
            form.add_error(None, "No se pudo guardar. Vuelve a intentarlo.")
        else:
            if previous != item.nombre:
                messages.success(request, f"«{previous}» ahora se llama «{item.nombre}».")
            else:
                messages.success(request, f"Se guardaron los cambios de «{item.nombre}».")
            return redirect("studio_catalog", kind=kind.slug)
    context = {"kind": kind, "form": form, "item": item, "total_videos": item.videos.count()}
    if kind.model is Categoria:
        context.update(category_cover_context(item))
    return render(request, "studio/catalog_form.html", context)


# ---------------------------------------------------------------------------
# Portadas de categorías
# ---------------------------------------------------------------------------

def parse_timestamp(raw):
    """Convierte «754», «12:34» o «1:02:03» en segundos. Devuelve None si no es válido."""
    parts = (raw or "").strip().split(":")
    if not 1 <= len(parts) <= 3 or not all(part.isascii() and part.isdecimal() and len(part) <= 6 for part in parts):
        return None
    numbers = [int(part) for part in parts]
    if any(number > 59 for number in numbers[1:]):
        return None
    seconds = 0
    for number in numbers:
        seconds = seconds * 60 + number
    return seconds


def video_choice_label(video):
    seconds = video.duracion_segundos
    if seconds is None:
        return video.nombre
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    duration = f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"
    return f"{video.nombre} · {duration}"


class CoverVideoSelect(forms.Select):
    """Opciones con la fuente del video y su miniatura para la vista previa en vivo."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        video = getattr(value, "instance", None)
        if video is not None:
            try:
                option["attrs"]["data-src"] = video.video.url if video.video else ""
                option["attrs"]["data-thumb"] = video.miniatura.url if video.miniatura else ""
            except Exception:
                logger.warning("No se pudo preparar la vista previa del video %s.", video.pk)
            if video.duracion_segundos:
                option["attrs"]["data-duration"] = video.duracion_segundos
        return option


class CategoryCoverForm(forms.Form):
    TIPOS = (("fotograma", "Fotograma del video"), ("miniatura", "Miniatura del video"))

    tipo = forms.ChoiceField(label="Tipo de portada", choices=TIPOS, initial="fotograma", widget=forms.RadioSelect)
    video = forms.ModelChoiceField(
        label="Video", queryset=Videos.objects.none(), empty_label="Selecciona un video",
        widget=CoverVideoSelect(attrs={"class": "input", "data-cover-video": ""}),
    )
    momento = forms.CharField(
        label="Momento", max_length=12, required=False,
        help_text="Minuto y segundo del fotograma, por ejemplo 12:34.",
        widget=forms.TextInput(attrs={
            "class": "input", "inputmode": "numeric", "placeholder": "12:34", "autocomplete": "off",
            "data-cover-time": "",
        }),
    )

    def __init__(self, *args, category, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["video"].queryset = category.videos.exclude(video="").order_by("nombre")
        self.fields["video"].label_from_instance = video_choice_label

    def clean(self):
        data = super().clean()
        video, raw = data.get("video"), (data.get("momento") or "").strip()
        if data.get("tipo") == "miniatura":
            if video and not video.miniatura:
                self.add_error("video", "Este video no tiene miniatura.")
            data["segundo"] = 0
            return data
        if not raw:
            self.add_error("momento", "Escribe el momento del fotograma.")
            return data
        second = parse_timestamp(raw)
        if second is None:
            self.add_error("momento", "Escribe el momento como 12:34 o en segundos.")
        elif video and video.duracion_segundos is not None and second >= video.duracion_segundos:
            self.add_error("momento", "El momento supera la duración del video.")
        else:
            data["segundo"] = second
        return data


def category_cover_context(category, cover_form=None):
    keys = marker_keys(category)
    titles = approved_marker_titles()
    covers = [
        {
            "item": cover,
            "momento": f"{cover.segundo // 60}:{cover.segundo % 60:02d}",
            "stale": (
                bool(cover.imagen) and cover.origen != PortadaCategoria.Origen.MINIATURA
                and cover.archivo_video != cover.video.video.name
            ),
        }
        for cover in studio_category_covers(category)
    ]
    return {
        "covers": covers,
        "unverified_count": sum(
            1 for cover in covers if cover["item"].imagen and not cover["item"].verificada and not cover["item"].descartada
        ),
        "cover_form": cover_form or CategoryCoverForm(category=category),
        "matched_titles": [title for title, _total in titles if nombre_normalizado(title) in keys],
        "marker_suggestions": [title for title, _total in titles][:200],
        "alias_candidates": alias_candidates(category, titles),
        "moments": marker_moments(category),
    }


@require_http_methods(["POST"])
@studio_required
def category_cover_add(request, pk):
    require_model_perm(request.user, "change", Categoria)
    category = get_object_or_404(Categoria, pk=pk)
    form = CategoryCoverForm(request.POST, category=category)
    edit_url = reverse("studio_catalog_edit", kwargs={"kind": "categorias", "pk": category.pk})
    if form.is_valid():
        video, second = form.cleaned_data["video"], form.cleaned_data["segundo"]
        thumbnail = form.cleaned_data["tipo"] == "miniatura"
        origen = PortadaCategoria.Origen.MINIATURA if thumbnail else PortadaCategoria.Origen.MANUAL
        stored = ""
        try:
            with transaction.atomic():
                cover, created = PortadaCategoria.objects.get_or_create(
                    origen=origen, categoria=category, video=video, segundo=second,
                    defaults={"verificada": True},
                )
                changes = []
                if cover.descartada or not cover.verificada:
                    cover.descartada, cover.verificada = False, True
                    changes += ["descartada", "verificada"]
                if thumbnail and not cover.imagen:
                    stored = copy_video_thumbnail(cover)
                    changes.append("imagen")
                if changes:
                    cover.save(update_fields=changes)
                if not thumbnail:
                    queue_video_cover_frames(video.pk)
        except CategoryCoverError as error:
            messages.error(request, str(error))
        except DatabaseError:
            if stored:
                discard_cover_file(stored)
            logger.exception("No se pudo agregar la portada de la categoría %s.", pk)
            messages.error(request, "No se pudo agregar la portada. Vuelve a intentarlo.")
        else:
            if not created:
                messages.info(request, "Esa portada ya estaba agregada; quedó aprobada.")
            elif thumbnail:
                messages.success(request, f"Se agregó la miniatura de «{video.nombre}» como portada.")
            else:
                messages.success(request, f"Se agregó el fotograma de «{video.nombre}». Se genera en segundo plano.")
        return redirect(f"{edit_url}#portadas")
    kind = get_catalog_kind("categorias")
    context = {
        "kind": kind,
        "form": CatalogItemForm(model=Categoria, instance=category),
        "item": category,
        "total_videos": category.videos.count(),
    }
    context.update(category_cover_context(category, form))
    return render(request, "studio/catalog_form.html", context, status=400)


COVER_ACTIONS = {
    "aprobar": ({"verificada": True, "descartada": False}, "Se aprobó la portada."),
    "descartar": ({"verificada": False, "descartada": True}, "Se descartó la portada; ya no aparecerá en el directorio."),
    "restaurar": ({"verificada": True, "descartada": False}, "Se restauró y aprobó la portada."),
}


@require_http_methods(["POST"])
@studio_required
def category_cover_action(request, pk):
    require_model_perm(request.user, "change", Categoria)
    cover = get_object_or_404(PortadaCategoria, pk=pk)
    category_id = _positive_int_value(request.POST.get("categoria"))
    if category_id is None or not Categoria.objects.filter(pk=category_id).exists():
        raise Http404("Esta categoría no existe.")
    action = COVER_ACTIONS.get(request.POST.get("accion", ""))
    if action is None:
        raise Http404("Esta acción no existe.")
    changes, message = action
    try:
        PortadaCategoria.objects.filter(pk=cover.pk).update(**changes)
    except DatabaseError:
        logger.exception("No se pudo cambiar la portada %s.", pk)
        messages.error(request, "No se pudo cambiar la portada. Vuelve a intentarlo.")
    else:
        if not changes["descartada"] and cover.origen != PortadaCategoria.Origen.MINIATURA:
            queue_video_cover_frames(cover.video_id)
        messages.success(request, message)
    edit_url = reverse("studio_catalog_edit", kwargs={"kind": "categorias", "pk": category_id})
    return redirect(f"{edit_url}#portadas")


@require_http_methods(["POST"])
@studio_required
def category_covers_approve_all(request, pk):
    require_model_perm(request.user, "change", Categoria)
    category = get_object_or_404(Categoria, pk=pk)
    ids = [
        cover.pk for cover in studio_category_covers(category)
        if cover.imagen and not cover.verificada and not cover.descartada
    ]
    try:
        approved = PortadaCategoria.objects.filter(pk__in=ids).update(verificada=True)
    except DatabaseError:
        logger.exception("No se pudieron aprobar las portadas de la categoría %s.", pk)
        messages.error(request, "No se pudieron aprobar las portadas. Vuelve a intentarlo.")
    else:
        messages.success(request, f"Se aprobaron {approved} portada{'' if approved == 1 else 's'}.")
    edit_url = reverse("studio_catalog_edit", kwargs={"kind": "categorias", "pk": category.pk})
    return redirect(f"{edit_url}#portadas")


def _positive_int_value(raw):
    text = (raw or "").strip()
    if text.isascii() and text.isdecimal() and len(text) <= 18 and int(text) > 0:
        return int(text)
    return None


@require_http_methods(["GET", "HEAD", "POST"])
@studio_required
def catalog_delete(request, kind, pk):
    kind = get_catalog_kind(kind)
    require_model_perm(request.user, "delete", kind.model)
    item = get_object_or_404(kind.model, pk=pk)
    total = item.videos.count()
    if request.method == "POST":
        name = item.nombre
        try:
            with transaction.atomic():
                item.delete()
        except DatabaseError:
            logger.exception("No se pudo eliminar %s %s.", kind.slug, pk)
            messages.error(request, "No se pudo eliminar. Vuelve a intentarlo.")
        else:
            messages.success(request, f"Se eliminó «{name}».")
        return redirect("studio_catalog", kind=kind.slug)
    effect = kind.delete_effect.format(
        count=total, plural="" if total == 1 else "s", plural_verb="" if total == 1 else "n"
    )
    return render(request, "studio/catalog_delete.html", {"kind": kind, "item": item, "effect": effect})


# ---------------------------------------------------------------------------
# Resumen
# ---------------------------------------------------------------------------

@require_safe
@studio_required
def dashboard(request):
    user = request.user
    stats, actions, pending_tasks = [], [], []
    context = {"stats": stats, "actions": actions, "pending_tasks": pending_tasks}

    pending_rights = 0
    if has_model_perm(user, "view", DerechosVideo):
        pending_rights = DerechosVideo.objects.filter(estado=EstadoRevision.PENDIENTE).count()

    if has_model_perm(user, "view", Videos):
        totals = Videos.objects.publicos().aggregate(
            total=Count("pk"), visits=Sum("visitas"), premium=Count("pk", filter=Q(es_premium=True))
        )
        video_hint = count_label(totals["premium"], "premium", "premium")
        if pending_rights:
            video_hint += f" · {pending_rights} por publicar"
        stats.append({
            "label": "Videos publicados", "value": totals["total"], "url": reverse("video_manager"),
            "hint": video_hint,
        })
        playback = ReproduccionesDiarias.objects.aggregate(total=Sum("total"), first_day=Min("dia"))
        stats.append({
            "label": "Reproducciones válidas", "value": playback["total"] or 0, "url": reverse("video_manager"),
            "hint": f"Primer registro: {playback['first_day']:%d/%m/%Y}" if playback["first_day"] else "Sin registros todavía",
        })
        stats.append({"label": "Aperturas históricas", "value": totals["visits"] or 0, "url": reverse("video_manager")})
        videos = Videos.objects.only("pk", "nombre", "miniatura")
        cutoff = timezone.localdate() - timedelta(days=29)
        most_played = list(
            ReproduccionesDiarias.objects.filter(dia__gte=cutoff).values("video_id")
            .annotate(reproducciones=Sum("total")).filter(reproducciones__gt=0).order_by("-reproducciones", "-video_id")[:5]
        )
        ranked_videos = videos.in_bulk(row["video_id"] for row in most_played)
        context["top_videos"] = []
        for row in most_played:
            video = ranked_videos.get(row["video_id"])
            if video:
                video.reproducciones = row["reproducciones"]
                context["top_videos"].append(video)
        context["recent_videos"] = videos.order_by("-pk")[:5]
        unclassified = Videos.objects.annotate(total_categorias=Count("categorias")).filter(total_categorias=0)
        context["unclassified_total"] = unclassified.count()
        context["unclassified_videos"] = unclassified.only("pk", "nombre", "miniatura").order_by("-pk")[:5]
        context["missing_duration"] = Videos.objects.filter(duracion_segundos__isnull=True).count()
        context["can_change_videos"] = has_model_perm(user, "change", Videos)
        context["can_view_videos"] = True

    if has_model_perm(user, "add", Videos):
        actions.append({"label": "Subir video", "url": reverse("video_manager_add"), "primary": True})

    if has_model_perm(user, "view", Actor):
        actor_counts = Actor.objects.aggregate(
            total=Count("pk"),
            approved=Count("pk", filter=Q(estado=EstadoRevision.APROBADO)),
            pending=Count("pk", filter=Q(estado=EstadoRevision.PENDIENTE)),
        )
        stats.append({
            "label": "Actores",
            "value": actor_counts["total"],
            "url": reverse("studio_catalog", kwargs={"kind": "actores"}),
            "hint": f"{actor_counts['approved']} aprobados · {actor_counts['pending']} pendientes",
        })
        if actor_counts["pending"]:
            pending_tasks.append({
                "label": "Perfiles de actores por aprobar",
                "value": actor_counts["pending"],
                "url": reverse("studio_catalog", kwargs={"kind": "actores"}) + "?estado=pendiente",
                "hint": "Revisa y aprueba fichas para mostrarlas en el catálogo.",
            })

    if user.is_superuser:
        week_ago = timezone.now() - timedelta(days=7)
        accounts = Usuario.objects.aggregate(
            total=Count("pk"),
            staff=Count("pk", filter=Q(is_staff=True, is_active=True)),
            new=Count("pk", filter=Q(date_joined__gte=week_ago)),
        )
        stats.append({
            "label": "Usuarios", "value": accounts["total"], "url": reverse("studio_users"),
            "hint": f"{accounts['new']} nuevos esta semana · {accounts['staff']} en el equipo",
        })
        actions.append({"label": "Nuevo usuario", "url": reverse("studio_user_add")})

    if has_model_perm(user, "view", DerechosVideo) and pending_rights:
        pending_tasks.insert(0, {
            "label": "Videos pendientes de publicación",
            "value": pending_rights,
            "url": reverse("studio_rights") + "?estado=pendiente",
            "hint": "Aprueba sus derechos para hacerlos públicos.",
        })
        actions.append({
            "label": f"Revisar publicación ({pending_rights})",
            "url": reverse("studio_rights") + "?estado=pendiente",
        })

    if has_model_perm(user, "view", RecursoMetadato):
        pending_resources = RecursoMetadato.objects.filter(estado=EstadoRevision.PENDIENTE).count()
        if pending_resources:
            pending_tasks.append({
                "label": "Fotos y medios por aprobar",
                "value": pending_resources,
                "url": reverse("studio_resources") + "?estado=pendiente",
                "hint": "Retratos, galerías y portadas pendientes.",
            })

    if has_model_perm(user, "view", MarcadorVideo):
        pending_markers = MarcadorVideo.objects.filter(estado=EstadoRevision.PENDIENTE).count()
        if pending_markers:
            pending_tasks.append({
                "label": "Marcadores por revisar",
                "value": pending_markers,
                "url": reverse("studio_markers") + "?estado=pendiente",
                "hint": "Capítulos y marcas de tiempo en videos.",
            })

    if has_model_perm(user, "add", Estudio):
        actions.append({"label": "Nuevo estudio", "url": reverse("studio_studio_add")})

    # If a team member only has permissions for simple catalog kinds, keep their dashboard helpful.
    if not stats:
        for kind in CATALOG_KINDS.values():
            if has_model_perm(user, "view", kind.model):
                stats.append({
                    "label": kind.plural, "value": kind.model.objects.count(),
                    "url": reverse("studio_catalog", kwargs={"kind": kind.slug}),
                })
            if has_model_perm(user, "add", kind.model):
                actions.append({"label": kind.new_label, "url": reverse("studio_catalog_add", kwargs={"kind": kind.slug})})

    return render(request, "studio/dashboard.html", context)


# ---------------------------------------------------------------------------
# Usuarios (solo superusuarios)
# ---------------------------------------------------------------------------

USER_FILTERS = {
    "todos": ("Todos", Q()),
    "equipo": ("Equipo", Q(is_staff=True)),
    "superusuarios": ("Superusuarios", Q(is_superuser=True)),
    "inactivos": ("Inactivos", Q(is_active=False)),
}


class GroupChoiceField(forms.ModelMultipleChoiceField):
    widget = forms.CheckboxSelectMultiple

    def label_from_instance(self, obj):
        return obj.name


class StudioUserFieldsMixin:
    def setup_fields(self):
        self.fields["email"].required = True
        self.fields["email"].label = "Correo electrónico"
        self.fields["first_name"].label = "Nombre"
        self.fields["last_name"].label = "Apellido"
        self.fields["email"].widget.attrs["autocomplete"] = "off"
        if "is_staff" in self.fields:
            self.fields["is_staff"].label = "Acceso al panel"
            self.fields["is_staff"].help_text = "Permite entrar a SoplaX Studio con los permisos de sus roles."

    def clean_email(self):
        email = normalize_account_email(self.cleaned_data.get("email"))
        duplicates = Usuario.objects.filter(email__iexact=email)
        if self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise forms.ValidationError("Ya existe una cuenta con este correo.")
        return email


class StudioUserForm(StudioUserFieldsMixin, forms.ModelForm):
    groups = GroupChoiceField(queryset=Group.objects.order_by("name"), required=False, label="Roles")

    class Meta:
        model = Usuario
        fields = ("first_name", "last_name", "email", "is_active", "is_staff", "is_superuser", "groups")

    def __init__(self, *args, acting_user, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup_fields()
        self.fields["is_active"].label = "Cuenta activa"
        self.fields["is_active"].help_text = "Las cuentas inactivas no pueden iniciar sesión."
        self.fields["is_superuser"].label = "Superusuario"
        self.fields["is_superuser"].help_text = "Tiene todos los permisos, incluida la gestión de usuarios y roles."
        if self.instance.pk == acting_user.pk:
            for name in ("is_active", "is_staff", "is_superuser"):
                self.fields[name].disabled = True
            self.fields["is_superuser"].help_text = "No puedes quitarte tu propio acceso."


class StudioUserCreateForm(StudioUserFieldsMixin, UserCreationForm):
    groups = GroupChoiceField(queryset=Group.objects.order_by("name"), required=False, label="Roles")

    class Meta:
        model = Usuario
        fields = ("first_name", "last_name", "email", "is_staff", "groups")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup_fields()
        self.instance.username = uuid4().hex
        for name in ("password1", "password2"):
            self.fields[name].validators.append(MaxLengthValidator(4096))
            self.fields[name].widget.attrs["autocomplete"] = "new-password"
        spanish_password_labels(self.fields, "password1", "password2")


PASSWORD_HELP = "Al menos 12 caracteres. No puede ser solo números, muy común ni parecida a los datos de la cuenta."


def spanish_password_labels(fields, first, second):
    fields[first].label = "Contraseña"
    fields[first].help_text = PASSWORD_HELP
    fields[second].label = "Confirma la contraseña"
    fields[second].help_text = "Escribe la misma contraseña para verificarla."


@require_safe
@superuser_required
def user_list(request):
    query = " ".join(request.GET.get("q", "").split())[:100]
    active_filter = request.GET.get("filtro", "todos")
    if active_filter not in USER_FILTERS:
        active_filter = "todos"
    users = Usuario.objects.filter(USER_FILTERS[active_filter][1]).prefetch_related("groups")
    for term in query.split():
        users = users.filter(
            Q(first_name__icontains=term) | Q(last_name__icontains=term)
            | Q(email__icontains=term) | Q(username__icontains=term)
        )
    page = Paginator(users.order_by("-is_superuser", "-is_staff", "-date_joined"), PAGE_SIZE).get_page(request.GET.get("page"))
    return render(
        request,
        "studio/user_list.html",
        {
            "page": page,
            "users": page.object_list,
            "query": query,
            "filters": [(key, label) for key, (label, _) in USER_FILTERS.items()],
            "active_filter": active_filter,
        },
    )


@require_http_methods(["GET", "HEAD", "POST"])
@superuser_required
def user_add(request):
    form = StudioUserCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                account = form.save()
        except DatabaseError:
            logger.exception("No se pudo crear un usuario desde el panel.")
            form.add_error(None, "No se pudo crear la cuenta. Vuelve a intentarlo.")
        else:
            messages.success(request, f"Se creó la cuenta de {account.email}.")
            return redirect("studio_users")
    return render(request, "studio/user_form.html", {"form": form, "account": None})


@require_http_methods(["GET", "HEAD", "POST"])
@superuser_required
def user_edit(request, pk):
    account = get_object_or_404(Usuario, pk=pk)
    form = StudioUserForm(request.POST or None, instance=account, acting_user=request.user)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                account = form.save()
        except DatabaseError:
            logger.exception("No se pudo actualizar el usuario %s.", pk)
            form.add_error(None, "No se pudieron guardar los cambios. Vuelve a intentarlo.")
        else:
            messages.success(request, f"Se guardaron los cambios de {account.email or account.username}.")
            return redirect("studio_users")
    return render(request, "studio/user_form.html", {"form": form, "account": account})


@require_http_methods(["GET", "HEAD", "POST"])
@superuser_required
def user_password(request, pk):
    account = get_object_or_404(Usuario, pk=pk)
    form = AccountSetPasswordForm(account, request.POST or None)
    spanish_password_labels(form.fields, "new_password1", "new_password2")
    form.fields["new_password1"].label = "Nueva contraseña"
    if request.method == "POST" and form.is_valid():
        form.save()
        if account.pk == request.user.pk:
            update_session_auth_hash(request, account)
        messages.success(request, f"Se cambió la contraseña de {account.email or account.username}.")
        return redirect("studio_user_edit", pk=account.pk)
    return render(request, "studio/user_password.html", {"form": form, "account": account})


# ---------------------------------------------------------------------------
# Roles (grupos de Django) con permisos sobre el contenido
# ---------------------------------------------------------------------------

ROLE_MODELS = (
    (Videos, "Videos"),
    (Categoria, "Categorías"),
    (Actor, "Actores"),
    (Idioma, "Idiomas"),
    (Postura, "Posturas"),
    (Estudio, "Estudios"),
    (AliasActor, "Alias profesionales"),
    (ReferenciaMetadatos, "Referencias de metadatos"),
    (MarcadorVideo, "Marcadores"),
    (HuellaVideo, "Huellas de video"),
    (RecursoMetadato, "Recursos de metadatos"),
    (DerechosVideo, "Derechos"),
)
ROLE_ACTIONS = (("view", "Ver"), ("add", "Crear"), ("change", "Editar"), ("delete", "Eliminar"))


def role_permissions():
    content_types = ContentType.objects.get_for_models(*(model for model, _ in ROLE_MODELS))
    permissions = Permission.objects.filter(content_type__in=content_types.values()).select_related("content_type")
    managed = {(perm.content_type.model, perm.codename.split("_", 1)[0]): perm for perm in permissions}
    managed.update({("seo", perm.codename): perm for perm in Permission.objects.filter(
        content_type__app_label="app", content_type__model="seosettings", codename__in=[name for name, _ in SEO_PERMISSIONS])})
    return managed


class RoleForm(forms.ModelForm):
    permisos = forms.ModelMultipleChoiceField(queryset=Permission.objects.none(), required=False)

    class Meta:
        model = Group
        fields = ("name",)
        labels = {"name": "Nombre del rol"}
        widgets = {"name": forms.TextInput(attrs={"autocomplete": "off"})}

    def __init__(self, *args, permissions, **kwargs):
        super().__init__(*args, **kwargs)
        self.managed = permissions
        self.fields["permisos"].queryset = Permission.objects.filter(pk__in=[p.pk for p in permissions.values()])
        if self.instance.pk:
            self.fields["permisos"].initial = list(
                self.instance.permissions.filter(pk__in=[p.pk for p in permissions.values()]).values_list("pk", flat=True)
            )

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        duplicates = Group.objects.filter(name__iexact=name)
        if self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise forms.ValidationError("Ya existe un rol con este nombre.")
        return name

    def selected_ids(self):
        if self.is_bound:
            return {str(value) for value in self.data.getlist(self.add_prefix("permisos"))}
        return {str(pk) for pk in self.fields["permisos"].initial or []}

    def matrix(self):
        selected = self.selected_ids()
        rows = []
        for model, label in ROLE_MODELS:
            cells = []
            for action, action_label in ROLE_ACTIONS:
                perm = self.managed.get((model._meta.model_name, action))
                cells.append({
                    "action": action_label,
                    "perm": perm,
                    "checked": perm is not None and str(perm.pk) in selected,
                })
            rows.append({"label": label, "cells": cells})
        return rows

    def seo_matrix(self):
        selected = self.selected_ids()
        return [{"perm": self.managed.get(("seo", name)), "label": label,
                 "checked": str(self.managed[("seo", name)].pk) in selected}
                for name, label in SEO_PERMISSIONS if ("seo", name) in self.managed]

    def save(self, commit=True):
        role = super().save(commit=commit)
        managed_ids = {perm.pk for perm in self.managed.values()}
        kept = role.permissions.exclude(pk__in=managed_ids)
        role.permissions.set(list(kept) + list(self.cleaned_data["permisos"]))
        return role


@require_safe
@superuser_required
def role_list(request):
    roles = Group.objects.annotate(
        total_users=Count("user", distinct=True), total_permissions=Count("permissions", distinct=True)
    ).order_by("name")
    return render(request, "studio/role_list.html", {"roles": roles, "actions": ROLE_ACTIONS})


@require_http_methods(["GET", "HEAD", "POST"])
@superuser_required
def role_form(request, pk=None):
    role = get_object_or_404(Group, pk=pk) if pk else Group()
    form = RoleForm(request.POST or None, instance=role, permissions=role_permissions())
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                role = form.save()
        except DatabaseError:
            logger.exception("No se pudo guardar el rol %s.", pk)
            form.add_error(None, "No se pudo guardar el rol. Vuelve a intentarlo.")
        else:
            messages.success(request, f"Se guardó el rol «{role.name}».")
            return redirect("studio_roles")
    return render(
        request,
        "studio/role_form.html",
        {"form": form, "role": role if pk else None, "matrix": form.matrix(), "actions": ROLE_ACTIONS},
    )


@require_http_methods(["GET", "HEAD", "POST"])
@superuser_required
def role_delete(request, pk):
    role = get_object_or_404(Group, pk=pk)
    members = role.user_set.count()
    if request.method == "POST":
        name = role.name
        try:
            role.delete()
        except DatabaseError:
            logger.exception("No se pudo eliminar el rol %s.", pk)
            messages.error(request, "No se pudo eliminar el rol. Vuelve a intentarlo.")
        else:
            messages.success(request, f"Se eliminó el rol «{name}».")
        return redirect("studio_roles")
    if members:
        message = (
            f"{count_label(members, 'persona perderá', 'personas perderán')} los permisos de este rol. "
            "Sus cuentas no se eliminan."
        )
    else:
        message = "Nadie tiene este rol asignado."
    return render(request, "studio/role_delete.html", {"role": role, "message": message})
