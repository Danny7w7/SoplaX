"""SoplaX Studio: módulos operativos (estudios, actores, derechos, recursos, marcadores, API y avanzado)."""
import logging
import os
import secrets
from functools import partial

from botocore.exceptions import BotoCoreError, ClientError
from django import forms
from django.contrib import messages
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.core.paginator import Paginator
from django.db import DatabaseError, transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_cache_control
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST, require_http_methods, require_safe

from .ingest_models import CredencialIngesta, huella_token_ingesta
from .metadata_admin import puede_copiar_retrato
from .models import (
    Actor, AliasActor, DerechosVideo, EstadoRevision, Estudio, HuellaVideo, MarcadorVideo,
    RecursoMetadato, ReferenciaMetadatos, Usuario, Videos,
)
from .sfw import sfw_active
from .studio import (
    PAGE_SIZE, count_label, has_model_perm, require_model_perm, studio_required, superuser_required,
)
from .theporndb import ThePornDBError, fetch_portrait
from .video_uploads import (
    MIB, THUMBNAIL_ACCEPT, THUMBNAIL_LIMIT_MIB, store_video_uploads, validate_thumbnail_upload, validate_video_upload,
)


logger = logging.getLogger(__name__)


def _apply_input_classes(form):
    for field in form.fields.values():
        if not isinstance(field.widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple, forms.HiddenInput)):
            field.widget.attrs.setdefault("class", "input")


def _log_change(user, obj, message):
    LogEntry.objects.log_actions(
        user_id=user.pk,
        queryset=type(obj).objects.filter(pk=obj.pk),
        action_flag=CHANGE,
        change_message=message,
        single_object=True,
    )


def _positive_int(raw):
    text = (raw or "").strip()
    if text.isascii() and text.isdecimal() and len(text) <= 18:
        value = int(text)
        if value > 0:
            return value
    return None


def format_seconds(seconds):
    if seconds is None:
        return "—"
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


# ---------------------------------------------------------------------------
# Estudios (productoras y redes)
# ---------------------------------------------------------------------------

ESTADO_FILTERS = (
    ("todos", "Todos"),
    (EstadoRevision.PENDIENTE, "Pendientes"),
    (EstadoRevision.APROBADO, "Aprobados"),
    (EstadoRevision.RECHAZADO, "Rechazados"),
    (EstadoRevision.RETIRADO, "Retirados"),
)


class StudioEstudioForm(forms.ModelForm):
    class Meta:
        model = Estudio
        fields = ("nombre", "nombre_corto", "estado", "url", "red", "superior", "descripcion", "descripcion_es")
        labels = {
            "nombre": "Nombre",
            "nombre_corto": "Nombre corto",
            "estado": "Estado",
            "url": "Sitio web",
            "red": "Red",
            "superior": "Productora superior",
            "descripcion": "Descripción",
            "descripcion_es": "Descripción (español)",
        }
        widgets = {
            "nombre": forms.TextInput(attrs={"autocomplete": "off"}),
            "nombre_corto": forms.TextInput(attrs={"autocomplete": "off"}),
            "url": forms.URLInput(attrs={"placeholder": "https://…"}),
            "descripcion": forms.Textarea(attrs={"rows": 4}),
            "descripcion_es": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        options = Estudio.objects.order_by("nombre")
        if self.instance.pk:
            options = options.exclude(pk=self.instance.pk)
        self.fields["red"].queryset = options
        self.fields["superior"].queryset = options
        self.fields["red"].empty_label = "Ninguna"
        self.fields["superior"].empty_label = "Ninguna"
        _apply_input_classes(self)

    def clean_nombre(self):
        name = " ".join(self.cleaned_data["nombre"].split())
        if not name:
            raise forms.ValidationError("Escribe un nombre para el estudio.")
        return name


@require_safe
@studio_required
def studio_list(request):
    require_model_perm(request.user, "view", Estudio)
    query = " ".join(request.GET.get("q", "").split())[:100]
    estado = request.GET.get("estado", "todos")
    valid_states = {key for key, _ in ESTADO_FILTERS}
    if estado not in valid_states:
        estado = "todos"
    items = Estudio.objects.select_related("red", "superior").annotate(total_videos=Count("videos", distinct=True))
    if estado != "todos":
        items = items.filter(estado=estado)
    if query:
        items = items.filter(Q(nombre__icontains=query) | Q(nombre_corto__icontains=query))
    page = Paginator(items.order_by("nombre", "pk"), PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "studio/estudio_list.html", {
        "page": page,
        "items": page.object_list,
        "query": query,
        "estado": estado,
        "filters": ESTADO_FILTERS,
        "total": Estudio.objects.count(),
        "can_add": has_model_perm(request.user, "add", Estudio),
        "can_change": has_model_perm(request.user, "change", Estudio),
        "can_delete": has_model_perm(request.user, "delete", Estudio),
    })


@require_http_methods(["GET", "HEAD", "POST"])
@studio_required
def studio_edit(request, pk=None):
    item = get_object_or_404(Estudio, pk=pk) if pk else None
    require_model_perm(request.user, "change" if item else "add", Estudio)
    form = StudioEstudioForm(request.POST or None, instance=item)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                saved = form.save()
        except DatabaseError:
            logger.exception("No se pudo guardar el estudio %s.", pk)
            form.add_error(None, "No se pudo guardar el estudio. Vuelve a intentarlo.")
        else:
            messages.success(request, f"Se guardó el estudio «{saved.nombre}».")
            return redirect("studio_studios")
    return render(request, "studio/estudio_form.html", {
        "form": form,
        "item": item,
        "total_videos": item.videos.count() if item else 0,
        "can_delete": bool(item and has_model_perm(request.user, "delete", Estudio)),
    })


@require_http_methods(["GET", "HEAD", "POST"])
@studio_required
def studio_delete(request, pk):
    require_model_perm(request.user, "delete", Estudio)
    item = get_object_or_404(Estudio, pk=pk)
    total = item.videos.count()
    if request.method == "POST":
        name = item.nombre
        try:
            with transaction.atomic():
                item.delete()
        except DatabaseError:
            logger.exception("No se pudo eliminar el estudio %s.", pk)
            messages.error(request, "No se pudo eliminar el estudio. Vuelve a intentarlo.")
        else:
            messages.success(request, f"Se eliminó el estudio «{name}».")
        return redirect("studio_studios")
    effect = (
        f"{count_label(total, 'video quedará', 'videos quedarán')} sin estudio asignado; los videos no se eliminan."
        if total else "Ningún video está vinculado a este estudio."
    )
    return render(request, "studio/confirm_delete.html", {
        "page_title": f"Eliminar {item.nombre}",
        "back_url": reverse("studio_studios"),
        "back_label": "Estudios",
        "title": f"¿Eliminar «{item.nombre}»?",
        "message": effect,
        "submit_label": "Sí, eliminar",
    })


# ---------------------------------------------------------------------------
# Actores: perfil completo, alias, fotos y publicación básica en Studio
# ---------------------------------------------------------------------------

class StudioActorProfileForm(forms.ModelForm):
    class Meta:
        model = Actor
        fields = ("nombre", "estado", "genero", "inicio_carrera", "fin_carrera", "biografia", "biografia_es")
        labels = {
            "nombre": "Nombre artístico",
            "estado": "Estado del perfil",
            "genero": "Género",
            "inicio_carrera": "Inicio de carrera (año)",
            "fin_carrera": "Fin de carrera (año)",
            "biografia": "Biografía",
            "biografia_es": "Biografía (español)",
        }
        help_texts = {
            "biografia_es": "Vacía, la página en español muestra la biografía en inglés.",
            "estado": "Solo los perfiles con estado Aprobado tienen página pública en el catálogo.",
            "genero": "Decide si aparece en la pestaña Actrices o Actores del directorio. Sin dato, solo sale en «Todos».",
        }
        widgets = {
            "nombre": forms.TextInput(attrs={"autocomplete": "off"}),
            "inicio_carrera": forms.NumberInput(attrs={"min": 1950, "max": 2100}),
            "fin_carrera": forms.NumberInput(attrs={"min": 1950, "max": 2100}),
            "biografia": forms.Textarea(attrs={"rows": 5}),
            "biografia_es": forms.Textarea(attrs={"rows": 5}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_input_classes(self)

    def clean_nombre(self):
        name = " ".join(self.cleaned_data["nombre"].split())
        if not name:
            raise forms.ValidationError("Escribe un nombre.")
        if Actor.objects.filter(nombre__iexact=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Ya existe un perfil con este nombre.")
        return name

    def clean(self):
        data = super().clean()
        start, end = data.get("inicio_carrera"), data.get("fin_carrera")
        if start and end and end < start:
            self.add_error("fin_carrera", "El año de fin debe ser igual o posterior al de inicio.")
        return data


class StudioAliasQuickForm(forms.ModelForm):
    class Meta:
        model = AliasActor
        fields = ("nombre", "estado")
        labels = {"nombre": "Nuevo alias", "estado": "Estado"}
        widgets = {"nombre": forms.TextInput(attrs={"autocomplete": "off", "placeholder": "Nombre alternativo"})}

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.actor = actor
        _apply_input_classes(self)


@require_http_methods(["GET", "HEAD", "POST"])
@studio_required
def actor_profile(request, pk):
    actor = get_object_or_404(Actor, pk=pk)
    require_model_perm(request.user, "view", Actor)
    can_change = has_model_perm(request.user, "change", Actor)
    if request.method == "POST" and not can_change:
        raise PermissionDenied
    form = StudioActorProfileForm(request.POST or None, instance=actor)
    if not can_change:
        for field in form.fields.values():
            field.disabled = True
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                actor = form.save()
        except DatabaseError:
            logger.exception("No se pudo guardar el perfil del actor %s.", pk)
            form.add_error(None, "No se pudo guardar el perfil. Vuelve a intentarlo.")
        else:
            messages.success(request, f"Se guardó el perfil de «{actor.nombre}».")
            return redirect("studio_actor_profile", pk=actor.pk)

    can_view_resources = has_model_perm(request.user, "view", RecursoMetadato)
    can_add_resource = has_model_perm(request.user, "add", RecursoMetadato) and actor.estado != EstadoRevision.RETIRADO
    resources = list(actor.recursos_metadatos.order_by("orden", "pk")) if can_view_resources else []

    can_view_aliases = has_model_perm(request.user, "view", AliasActor)
    can_add_alias = has_model_perm(request.user, "add", AliasActor) and actor.estado != EstadoRevision.RETIRADO
    can_delete_alias = has_model_perm(request.user, "delete", AliasActor)
    aliases = list(actor.alias_profesionales.select_related("estudio").order_by("nombre")) if can_view_aliases else []
    alias_form = StudioAliasQuickForm(actor=actor) if can_add_alias else None

    return render(request, "studio/actor_profile.html", {
        "actor": actor,
        "form": form,
        "can_change": can_change,
        "can_delete": has_model_perm(request.user, "delete", Actor),
        "total_videos": actor.videos.count(),
        "resources": resources,
        "can_view_resources": can_view_resources,
        "can_add_resource": can_add_resource,
        "can_change_resource": has_model_perm(request.user, "change", RecursoMetadato),
        "aliases": aliases,
        "alias_form": alias_form,
        "can_view_aliases": can_view_aliases,
        "can_add_alias": can_add_alias,
        "can_delete_alias": can_delete_alias,
        "can_theporndb": (
            can_change
            and has_model_perm(request.user, "change", ReferenciaMetadatos)
            and actor.estado != EstadoRevision.RETIRADO
        ),
        "can_merge": request.user.is_superuser and actor.estado != EstadoRevision.RETIRADO,
    })


@require_POST
@studio_required
def actor_alias_add(request, pk):
    require_model_perm(request.user, "add", AliasActor)
    actor = get_object_or_404(Actor, pk=pk)
    if actor.estado == EstadoRevision.RETIRADO:
        raise Http404
    form = StudioAliasQuickForm(request.POST, actor=actor)
    if form.is_valid():
        try:
            form.save()
        except DatabaseError:
            logger.exception("No se pudo agregar el alias para el actor %s.", pk)
            messages.error(request, "No se pudo guardar el alias.")
        else:
            messages.success(request, f"Se agregó el alias «{form.instance.nombre}».")
    else:
        errors = " ".join(str(msg) for msgs in form.errors.values() for msg in msgs)
        messages.error(request, errors or "Revisa el alias ingresado.")
    return redirect("studio_actor_profile", pk=actor.pk)


@require_POST
@studio_required
def actor_alias_delete(request, pk, alias_pk):
    require_model_perm(request.user, "delete", AliasActor)
    alias = get_object_or_404(AliasActor, pk=alias_pk, actor_id=pk)
    name = alias.nombre
    try:
        alias.delete()
    except DatabaseError:
        logger.exception("No se pudo eliminar el alias %s.", alias_pk)
        messages.error(request, "No se pudo eliminar el alias.")
    else:
        messages.success(request, f"Se eliminó el alias «{name}».")
    return redirect("studio_actor_profile", pk=pk)


@require_POST
@studio_required
def actors_publish_basic(request):
    require_model_perm(request.user, "change", Actor)
    public_videos = Videos.objects.publicos().exclude(video="").filter(actores=OuterRef("pk"))
    with transaction.atomic():
        actors = list(Actor.objects.select_for_update().filter(
            Exists(public_videos),
            estado=EstadoRevision.PENDIENTE,
            biografia="",
            inicio_carrera__isnull=True,
            fin_carrera__isnull=True,
        ).order_by("pk"))
        for actor in actors:
            actor.estado = EstadoRevision.APROBADO
            actor.save(update_fields=["estado", "actualizado_en"])
            _log_change(request.user, actor, "Se publicó la ficha básica con sus videos de SoplaX.")
    if actors:
        messages.success(request, f"Se publicaron {count_label(len(actors), 'ficha básica', 'fichas básicas')} de actores.")
    else:
        messages.info(request, "No hay fichas básicas pendientes con videos públicos para aprobar.")
    return redirect("studio_catalog", kind="actores")


# ---------------------------------------------------------------------------
# Publicación y derechos (DerechosVideo)
# ---------------------------------------------------------------------------

RIGHTS_FILTERS = (
    ("pendiente", "Pendientes"),
    ("aprobado", "Aprobados"),
    ("rechazado", "Rechazados"),
    ("retirado", "Retirados"),
    ("sin_expediente", "Sin expediente"),
    ("todos", "Todos"),
)


class StudioDerechosForm(forms.ModelForm):
    class Meta:
        model = DerechosVideo
        fields = (
            "estado", "distribucion", "mayoria_edad", "consentimiento",
            "referencia_privada", "evidencia", "vence", "restricciones", "motivo",
        )
        labels = {
            "estado": "Estado de publicación",
            "distribucion": "Distribución autorizada en SoplaX",
            "mayoria_edad": "Mayoría de edad verificada",
            "consentimiento": "Consentimiento verificado",
            "referencia_privada": "Referencia del expediente privado",
            "evidencia": "Adjuntar evidencia (PDF)",
            "vence": "Fecha de vencimiento (opcional)",
            "restricciones": "Restricciones de distribución",
            "motivo": "Notas o motivo editorial",
        }
        help_texts = {
            "estado": "Aprobar con todos los requisitos habilita el video en el catálogo público.",
            "evidencia": "Archivo PDF privado de hasta 10 MiB. Se almacena fuera del acceso público.",
        }
        widgets = {
            "evidencia": forms.FileInput(attrs={"accept": "application/pdf,.pdf"}),
            "vence": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "restricciones": forms.Textarea(attrs={"rows": 2}),
            "motivo": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, can_edit=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not can_edit:
            self.fields.pop("evidencia", None)
            self.fields.pop("referencia_privada", None)
            for field in self.fields.values():
                field.disabled = True
        _apply_input_classes(self)

    def clean_evidencia(self):
        file = self.cleaned_data.get("evidencia")
        if isinstance(file, UploadedFile):
            if file.size > 10 * MIB or file.read(5) != b"%PDF-":
                raise forms.ValidationError("Selecciona un PDF válido de hasta 10 MiB.")
            file.seek(0)
            file.content_type = "application/pdf"
        return file


@require_safe
@studio_required
def rights_list(request):
    require_model_perm(request.user, "view", DerechosVideo)
    query = " ".join(request.GET.get("q", "").split())[:100]
    estado = request.GET.get("estado", "pendiente")
    valid = {key for key, _ in RIGHTS_FILTERS}
    if estado not in valid:
        estado = "pendiente"

    videos = Videos.objects.select_related("derechos").annotate(
        es_publico=Exists(Videos.objects.publicos().exclude(video="").filter(pk=OuterRef("pk"))),
    )
    if estado == "sin_expediente":
        videos = videos.filter(derechos__isnull=True)
    elif estado in {EstadoRevision.PENDIENTE, EstadoRevision.APROBADO, EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO}:
        videos = videos.filter(derechos__estado=estado)
    if query:
        videos = videos.filter(Q(nombre__icontains=query) | Q(descripcion__icontains=query))
    page = Paginator(videos.order_by("-pk"), PAGE_SIZE).get_page(request.GET.get("page"))

    pending_count = DerechosVideo.objects.filter(estado=EstadoRevision.PENDIENTE).count()
    approved_count = DerechosVideo.objects.filter(estado=EstadoRevision.APROBADO).count()
    return render(request, "studio/rights_list.html", {
        "page": page,
        "videos": page.object_list,
        "query": query,
        "estado": estado,
        "filters": RIGHTS_FILTERS,
        "pending_count": pending_count,
        "approved_count": approved_count,
        "can_change": has_model_perm(request.user, "change", DerechosVideo),
        "can_add": has_model_perm(request.user, "add", DerechosVideo),
        "can_edit_video": has_model_perm(request.user, "change", Videos),
    })


@require_http_methods(["GET", "HEAD", "POST"])
@studio_required
def rights_edit(request, video_id):
    video = get_object_or_404(Videos, pk=video_id)
    rights = DerechosVideo.objects.filter(video=video).first()
    if rights is None:
        can_write = has_model_perm(request.user, "add", DerechosVideo)
        if not can_write:
            require_model_perm(request.user, "view", DerechosVideo)
        instance = DerechosVideo(video=video)
    else:
        require_model_perm(request.user, "view", DerechosVideo)
        can_write = has_model_perm(request.user, "change", DerechosVideo)
        instance = rights

    if request.method == "POST" and not can_write:
        raise PermissionDenied

    form = StudioDerechosForm(request.POST or None, request.FILES or None, instance=instance, can_edit=can_write)
    if request.method == "POST" and form.is_valid():
        uploaded = ("evidencia",) if isinstance(form.cleaned_data.get("evidencia"), UploadedFile) else ()
        obj = form.save(commit=False)
        obj.video = video
        try:
            with store_video_uploads(obj, fields=uploaded), transaction.atomic():
                obj.save()
                if obj.estado == EstadoRevision.APROBADO:
                    Videos.objects.filter(pk=video.pk, fecha_publicacion__isnull=True).update(
                        fecha_publicacion=timezone.now(),
                    )
        except (DatabaseError, OSError, BotoCoreError, ClientError):
            logger.exception("No se pudo guardar la revisión de derechos del video %s.", video_id)
            form.add_error(None, "No se pudo guardar la revisión de derechos. Vuelve a intentarlo.")
        else:
            if obj.estado == EstadoRevision.APROBADO:
                messages.success(request, f"Derechos aprobados. «{video.nombre}» ya puede verse en el catálogo.")
            else:
                messages.success(request, f"Se actualizó la revisión de derechos de «{video.nombre}».")
            return redirect("studio_rights_edit", video_id=video.pk)

    is_public = Videos.objects.publicos().exclude(video="").filter(pk=video.pk).exists()
    response = render(request, "studio/rights_form.html", {
        "video": video,
        "rights": rights,
        "form": form,
        "can_write": can_write,
        "can_download_evidence": bool(rights and rights.evidencia and has_model_perm(request.user, "change", DerechosVideo)),
        "can_edit_video": has_model_perm(request.user, "change", Videos),
        "is_public": is_public,
    })
    patch_cache_control(response, private=True, no_store=True)
    return response


@require_GET
@studio_required
def rights_evidence_download(request, pk):
    require_model_perm(request.user, "change", DerechosVideo)
    obj = get_object_or_404(DerechosVideo, pk=pk)
    if not obj.evidencia:
        raise Http404
    try:
        file = obj.evidencia.open("rb")
    except FileNotFoundError as error:
        raise Http404 from error
    try:
        _log_change(request.user, obj, "Descarga de evidencia privada.")
    except Exception:
        file.close()
        raise
    response = FileResponse(file, as_attachment=True, filename="evidencia.pdf", content_type="application/pdf")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


# ---------------------------------------------------------------------------
# Fotos y medios (RecursoMetadato)
# ---------------------------------------------------------------------------

class StudioRecursoForm(forms.ModelForm):
    copiar_retrato = forms.BooleanField(
        label="Copiar retrato desde ThePornDB al almacenamiento de SoplaX",
        required=False,
        help_text="Marca Aprobado e indica la referencia de autorización para copiar el retrato.",
    )

    class Meta:
        model = RecursoMetadato
        fields = ("tipo", "actor", "video", "estudio", "estado", "autorizacion", "archivo", "variante", "orden", "url_origen")
        labels = {
            "tipo": "Tipo de medio",
            "actor": "Actor o actriz",
            "video": "Video",
            "estudio": "Estudio",
            "estado": "Estado",
            "autorizacion": "Autorización de uso",
            "archivo": "Archivo (imagen o tráiler)",
            "variante": "Variante (opcional)",
            "orden": "Orden",
            "url_origen": "URL de referencia (opcional)",
        }
        help_texts = {
            "archivo": f"Imagen JPG, PNG o WebP (hasta {THUMBNAIL_LIMIT_MIB} MiB) o tráiler MP4.",
        }
        widgets = {
            "archivo": forms.FileInput(attrs={"accept": f"{THUMBNAIL_ACCEPT},.mp4,video/mp4"}),
            "variante": forms.TextInput(attrs={"autocomplete": "off", "placeholder": "principal, perfil…"}),
            "autorizacion": forms.TextInput(attrs={"autocomplete": "off", "placeholder": "Referencia interna del permiso"}),
            "url_origen": forms.URLInput(attrs={"placeholder": "https://…"}),
        }

    def __init__(self, *args, show_copy_portrait=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["actor"].queryset = Actor.objects.exclude(estado=EstadoRevision.RETIRADO).order_by("nombre")
        self.fields["video"].queryset = Videos.objects.order_by("-pk")
        self.fields["estudio"].queryset = Estudio.objects.order_by("nombre")
        self.fields["actor"].empty_label = "Ninguno"
        self.fields["video"].empty_label = "Ninguno"
        self.fields["estudio"].empty_label = "Ninguno"
        if not show_copy_portrait:
            self.fields.pop("copiar_retrato", None)
        _apply_input_classes(self)

    def clean_archivo(self):
        file = self.cleaned_data.get("archivo")
        if not isinstance(file, UploadedFile):
            return file
        if (self.cleaned_data.get("tipo") or self.data.get("tipo")) == RecursoMetadato.Tipo.TRAILER:
            return validate_video_upload(file)
        return validate_thumbnail_upload(file)

    def clean(self):
        data = super().clean()
        if not data.get("copiar_retrato") or self.errors:
            return data
        resource = self.instance
        if (
            not puede_copiar_retrato(resource)
            or data.get("url_origen") != resource.url_origen
            or data.get("actor") != resource.actor
            or data.get("tipo") != resource.tipo
            or data.get("video")
            or data.get("estudio")
        ):
            self.add_error("copiar_retrato", "Conserva el retrato original y su referencia para copiarlo.")
        elif data.get("estado") != EstadoRevision.APROBADO or not (data.get("autorizacion") or "").strip():
            self.add_error("copiar_retrato", "Selecciona Aprobado e indica la referencia de autorización de uso.")
        elif data.get("archivo"):
            self.add_error("copiar_retrato", "Selecciona una sola fuente para el archivo.")
        else:
            try:
                content = fetch_portrait(resource.url_origen, max_bytes=THUMBNAIL_LIMIT_MIB * MIB)
                data["archivo"] = validate_thumbnail_upload(SimpleUploadedFile("retrato", content))
            except (ThePornDBError, ValidationError) as error:
                self.add_error("copiar_retrato", error if isinstance(error, ValidationError) else str(error))
        return data


@require_safe
@studio_required
def resources_list(request):
    require_model_perm(request.user, "view", RecursoMetadato)
    query = " ".join(request.GET.get("q", "").split())[:100]
    estado = request.GET.get("estado", "todos")
    tipo = request.GET.get("tipo", "")
    actor_id = _positive_int(request.GET.get("actor"))
    video_id = _positive_int(request.GET.get("video"))

    items = RecursoMetadato.objects.select_related("actor", "video", "estudio", "referencia")
    if estado in {key for key, _ in ESTADO_FILTERS if key != "todos"}:
        items = items.filter(estado=estado)
    else:
        estado = "todos"
    if tipo in RecursoMetadato.Tipo.values:
        items = items.filter(tipo=tipo)
    else:
        tipo = ""
    if actor_id:
        items = items.filter(actor_id=actor_id)
    if video_id:
        items = items.filter(video_id=video_id)
    if query:
        items = items.filter(
            Q(actor__nombre__icontains=query)
            | Q(video__nombre__icontains=query)
            | Q(estudio__nombre__icontains=query)
            | Q(autorizacion__icontains=query)
        )
    page = Paginator(items.order_by("-pk"), PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "studio/resource_list.html", {
        "page": page,
        "items": page.object_list,
        "query": query,
        "estado": estado,
        "tipo": tipo,
        "actor_filter": Actor.objects.filter(pk=actor_id).first() if actor_id else None,
        "video_filter": Videos.objects.filter(pk=video_id).first() if video_id else None,
        "filters": ESTADO_FILTERS,
        "tipos": RecursoMetadato.Tipo.choices,
        "pending_count": RecursoMetadato.objects.filter(estado=EstadoRevision.PENDIENTE).count(),
        "can_add": has_model_perm(request.user, "add", RecursoMetadato),
        "can_change": has_model_perm(request.user, "change", RecursoMetadato),
        "can_delete": has_model_perm(request.user, "delete", RecursoMetadato),
    })


@require_http_methods(["GET", "HEAD", "POST"])
@studio_required
def resource_edit(request, pk=None):
    item = get_object_or_404(RecursoMetadato.objects.select_related("actor", "video", "estudio", "referencia"), pk=pk) if pk else None
    require_model_perm(request.user, "change" if item else "add", RecursoMetadato)

    initial = {}
    if item is None:
        actor_id = _positive_int(request.GET.get("actor"))
        video_id = _positive_int(request.GET.get("video"))
        estudio_id = _positive_int(request.GET.get("estudio"))
        tipo = request.GET.get("tipo", "")
        if actor_id and Actor.objects.filter(pk=actor_id).exists():
            initial["actor"] = actor_id
        elif video_id and Videos.objects.filter(pk=video_id).exists():
            initial["video"] = video_id
        elif estudio_id and Estudio.objects.filter(pk=estudio_id).exists():
            initial["estudio"] = estudio_id
        if tipo in RecursoMetadato.Tipo.values:
            initial["tipo"] = tipo

    can_copy = puede_copiar_retrato(item)
    form = StudioRecursoForm(
        request.POST or None,
        request.FILES or None,
        instance=item,
        initial=initial,
        show_copy_portrait=can_copy,
    )
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        uploaded = ("archivo",) if isinstance(form.cleaned_data.get("archivo"), UploadedFile) else ()
        try:
            with store_video_uploads(obj, fields=uploaded), transaction.atomic():
                obj.save()
        except (DatabaseError, OSError, BotoCoreError, ClientError):
            logger.exception("No se pudo guardar el recurso %s.", pk)
            form.add_error(None, "No se pudo guardar el recurso. Vuelve a intentarlo.")
        else:
            messages.success(request, "Se guardó el recurso de medios.")
            if obj.actor_id and request.GET.get("from") == "actor":
                return redirect("studio_actor_profile", pk=obj.actor_id)
            return redirect("studio_resources")

    return render(request, "studio/resource_form.html", {
        "form": form,
        "item": item,
        "can_delete": bool(item and has_model_perm(request.user, "delete", RecursoMetadato)),
        "hide_preview": sfw_active(request),
    })


@require_http_methods(["GET", "HEAD", "POST"])
@studio_required
def resource_delete(request, pk):
    require_model_perm(request.user, "delete", RecursoMetadato)
    item = get_object_or_404(RecursoMetadato, pk=pk)
    if request.method == "POST":
        label = str(item)
        try:
            with transaction.atomic():
                item.delete()
        except DatabaseError:
            logger.exception("No se pudo eliminar el recurso %s.", pk)
            messages.error(request, "No se pudo eliminar el recurso.")
        else:
            messages.success(request, f"Se eliminó «{label}».")
        return redirect("studio_resources")
    return render(request, "studio/confirm_delete.html", {
        "page_title": "Eliminar recurso",
        "back_url": reverse("studio_resources"),
        "back_label": "Fotos y medios",
        "title": f"¿Eliminar «{item}»?",
        "message": "El recurso dejará de aparecer en el perfil o video asociado.",
        "submit_label": "Sí, eliminar",
    })


# ---------------------------------------------------------------------------
# Marcadores de tiempo (MarcadorVideo)
# ---------------------------------------------------------------------------

class StudioMarcadorForm(forms.ModelForm):
    class Meta:
        model = MarcadorVideo
        fields = ("video", "titulo", "inicio", "fin", "estado")
        labels = {
            "video": "Video",
            "titulo": "Etiqueta del marcador",
            "inicio": "Inicio (segundos)",
            "fin": "Fin (segundos, opcional)",
            "estado": "Estado",
        }
        widgets = {
            "titulo": forms.TextInput(attrs={"autocomplete": "off"}),
            "inicio": forms.NumberInput(attrs={"min": 0}),
            "fin": forms.NumberInput(attrs={"min": 0}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["video"].queryset = Videos.objects.order_by("-pk")
        _apply_input_classes(self)


@require_safe
@studio_required
def markers_list(request):
    require_model_perm(request.user, "view", MarcadorVideo)
    query = " ".join(request.GET.get("q", "").split())[:100]
    estado = request.GET.get("estado", "todos")
    video_id = _positive_int(request.GET.get("video"))

    items = MarcadorVideo.objects.select_related("video")
    if estado in {key for key, _ in ESTADO_FILTERS if key != "todos"}:
        items = items.filter(estado=estado)
    else:
        estado = "todos"
    if video_id:
        items = items.filter(video_id=video_id)
    if query:
        items = items.filter(Q(titulo__icontains=query) | Q(video__nombre__icontains=query))
    page = Paginator(items.order_by("-pk"), PAGE_SIZE).get_page(request.GET.get("page"))

    rows = []
    for item in page.object_list:
        if item.estado == EstadoRevision.APROBADO:
            file_status = "Validado" if item.archivo_validado == item.video.video.name else "Reemplazado"
        else:
            file_status = "Por revisar"
        rows.append({
            "item": item,
            "inicio_fmt": format_seconds(item.inicio),
            "fin_fmt": format_seconds(item.fin) if item.fin is not None else "",
            "file_status": file_status,
        })
    return render(request, "studio/marker_list.html", {
        "page": page,
        "rows": rows,
        "query": query,
        "estado": estado,
        "video_filter": Videos.objects.filter(pk=video_id).first() if video_id else None,
        "filters": ESTADO_FILTERS,
        "pending_count": MarcadorVideo.objects.filter(estado=EstadoRevision.PENDIENTE).count(),
        "can_add": has_model_perm(request.user, "add", MarcadorVideo),
        "can_change": has_model_perm(request.user, "change", MarcadorVideo),
        "can_delete": has_model_perm(request.user, "delete", MarcadorVideo),
    })


@require_http_methods(["GET", "HEAD", "POST"])
@studio_required
def marker_edit(request, pk=None):
    item = get_object_or_404(MarcadorVideo.objects.select_related("video"), pk=pk) if pk else None
    require_model_perm(request.user, "change" if item else "add", MarcadorVideo)
    initial = {}
    if item is None:
        video_id = _positive_int(request.GET.get("video"))
        if video_id and Videos.objects.filter(pk=video_id).exists():
            initial["video"] = video_id
    form = StudioMarcadorForm(request.POST or None, instance=item, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                saved = form.save()
        except DatabaseError:
            logger.exception("No se pudo guardar el marcador %s.", pk)
            form.add_error(None, "No se pudo guardar el marcador.")
        else:
            messages.success(request, f"Se guardó el marcador «{saved.titulo}».")
            return redirect("studio_markers")
    return render(request, "studio/marker_form.html", {
        "form": form,
        "item": item,
        "can_delete": bool(item and has_model_perm(request.user, "delete", MarcadorVideo)),
    })


@require_http_methods(["GET", "HEAD", "POST"])
@studio_required
def marker_delete(request, pk):
    require_model_perm(request.user, "delete", MarcadorVideo)
    item = get_object_or_404(MarcadorVideo, pk=pk)
    if request.method == "POST":
        title = item.titulo
        try:
            item.delete()
        except DatabaseError:
            logger.exception("No se pudo eliminar el marcador %s.", pk)
            messages.error(request, "No se pudo eliminar el marcador.")
        else:
            messages.success(request, f"Se eliminó el marcador «{title}».")
        return redirect("studio_markers")
    return render(request, "studio/confirm_delete.html", {
        "page_title": f"Eliminar {item.titulo}",
        "back_url": reverse("studio_markers"),
        "back_label": "Marcadores",
        "title": f"¿Eliminar «{item.titulo}»?",
        "message": f"Se quitará este marcador del video «{item.video.nombre}».",
        "submit_label": "Sí, eliminar",
    })


# ---------------------------------------------------------------------------
# API de carga: credenciales (solo superusuarios)
# ---------------------------------------------------------------------------

class StudioApiCredentialCreateForm(forms.ModelForm):
    generar_token = forms.BooleanField(
        label="Generar token seguro automáticamente",
        required=False,
        initial=True,
        help_text="Se mostrará una sola vez al crear la credencial para que lo guardes en tu gestor de secretos.",
    )
    token = forms.RegexField(
        r"\A[0-9a-f]{64}\Z",
        label="Token manual (64 caracteres hexadecimales)",
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text="Déjalo vacío si activaste la generación automática.",
    )

    class Meta:
        model = CredencialIngesta
        fields = ("nombre", "usuario", "activa")
        labels = {
            "nombre": "Nombre de la credencial",
            "usuario": "Cuenta del equipo",
            "activa": "Activa",
        }
        widgets = {"nombre": forms.TextInput(attrs={"autocomplete": "off", "placeholder": "Ej. Automatización de cargas"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["usuario"].queryset = Usuario.objects.filter(is_staff=True, is_active=True).order_by("email", "username")
        self.fields["usuario"].help_text = "La API actuará con los permisos asignados a esta cuenta."
        _apply_input_classes(self)

    def clean_usuario(self):
        user = self.cleaned_data["usuario"]
        if not user.is_staff or not user.is_active:
            raise forms.ValidationError("Selecciona una cuenta activa del equipo.")
        return user

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if data.get("generar_token"):
            token = secrets.token_hex(32)
        else:
            token = (data.get("token") or "").strip()
            if not token:
                self.add_error("token", "Escribe un token hexadecimal de 64 caracteres o activa la generación automática.")
                return data
        digest = huella_token_ingesta(token)
        if CredencialIngesta.objects.filter(huella=digest).exists():
            self.add_error("token", "Ese token ya está registrado.")
            return data
        self.generated_token = token if data.get("generar_token") else ""
        self.token_digest = digest
        return data


class StudioApiCredentialEditForm(forms.ModelForm):
    class Meta:
        model = CredencialIngesta
        fields = ("nombre", "activa")
        labels = {"nombre": "Nombre de la credencial", "activa": "Activa"}
        widgets = {"nombre": forms.TextInput(attrs={"autocomplete": "off"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_input_classes(self)


@require_safe
@superuser_required
def api_credentials_list(request):
    credentials = CredencialIngesta.objects.select_related("usuario").order_by("-activa", "-creada_en")
    response = render(request, "studio/api_list.html", {"credentials": credentials})
    patch_cache_control(response, private=True, no_store=True)
    return response


@sensitive_post_parameters("token")
@require_http_methods(["GET", "HEAD", "POST"])
@superuser_required
def api_credential_add(request):
    form = StudioApiCredentialCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        credential = form.save(commit=False)
        credential.huella = form.token_digest
        try:
            with transaction.atomic():
                credential.save()
        except DatabaseError:
            logger.exception("No se pudo crear la credencial de API.")
            form.add_error(None, "No se pudo guardar la credencial. Vuelve a intentarlo.")
        else:
            if form.generated_token:
                response = render(request, "studio/api_token_created.html", {
                    "credential": credential,
                    "token": form.generated_token,
                })
                patch_cache_control(response, private=True, no_store=True)
                return response
            messages.success(request, f"Se creó la credencial «{credential.nombre}».")
            return redirect("studio_api_credentials")
    response = render(request, "studio/api_form.html", {"form": form, "credential": None})
    patch_cache_control(response, private=True, no_store=True)
    return response


@require_http_methods(["GET", "HEAD", "POST"])
@superuser_required
def api_credential_edit(request, pk):
    credential = get_object_or_404(CredencialIngesta.objects.select_related("usuario"), pk=pk)
    form = StudioApiCredentialEditForm(request.POST or None, instance=credential)
    if request.method == "POST" and form.is_valid():
        try:
            form.save()
        except DatabaseError:
            logger.exception("No se pudo actualizar la credencial %s.", pk)
            form.add_error(None, "No se pudieron guardar los cambios.")
        else:
            messages.success(request, f"Se actualizó la credencial «{credential.nombre}».")
            return redirect("studio_api_credentials")
    response = render(request, "studio/api_form.html", {"form": form, "credential": credential})
    patch_cache_control(response, private=True, no_store=True)
    return response


@require_POST
@superuser_required
def api_credential_toggle(request, pk):
    credential = get_object_or_404(CredencialIngesta, pk=pk)
    credential.activa = not credential.activa
    credential.save(update_fields=["activa"])
    state = "activó" if credential.activa else "desactivó"
    messages.success(request, f"Se {state} la credencial «{credential.nombre}».")
    return redirect("studio_api_credentials")


@require_http_methods(["GET", "HEAD", "POST"])
@superuser_required
def api_credential_delete(request, pk):
    credential = get_object_or_404(CredencialIngesta, pk=pk)
    if request.method == "POST":
        name = credential.nombre
        credential.delete()
        messages.success(request, f"Se eliminó la credencial «{name}».")
        return redirect("studio_api_credentials")
    return render(request, "studio/confirm_delete.html", {
        "page_title": f"Eliminar {credential.nombre}",
        "back_url": reverse("studio_api_credentials"),
        "back_label": "API de carga",
        "title": f"¿Eliminar la credencial «{credential.nombre}»?",
        "message": "Cualquier automatización que use este token dejará de tener acceso de inmediato.",
        "submit_label": "Sí, eliminar",
    })


# ---------------------------------------------------------------------------
# Herramientas avanzadas (lo técnico / infrecuente separado del día a día)
# ---------------------------------------------------------------------------

def has_advanced_access(user):
    if not (user.is_authenticated and user.is_active and user.is_staff):
        return False
    if user.is_superuser:
        return True
    return any(
        has_model_perm(user, "view", model)
        for model in (ReferenciaMetadatos, AliasActor, HuellaVideo)
    )


@require_safe
@studio_required
def advanced_hub(request):
    user = request.user
    if not has_advanced_access(user):
        raise PermissionDenied

    theporndb_configured = bool(os.getenv("THEPORNDB_API_TOKEN", "").strip())
    can_import_theporndb = (
        has_model_perm(user, "change", ReferenciaMetadatos)
        and has_model_perm(user, "change", Videos)
    )

    external_tools = []
    if has_model_perm(user, "view", ReferenciaMetadatos):
        external_tools.append({
            "label": "Videos con fuente externa",
            "description": "Referencias guardadas al importar metadatos de proveedores.",
            "count": ReferenciaMetadatos.objects.filter(tipo="video").values("video_id").distinct().count(),
            "url": reverse("admin:app_referenciametadatos_changelist") + "?tipo__exact=video",
        })
        external_tools.append({
            "label": "Etiquetas externas por revisar",
            "description": "Etiquetas recibidas de proveedores pendientes de mapear a categorías o posturas locales.",
            "count": ReferenciaMetadatos.objects.filter(tipo="etiqueta", estado=EstadoRevision.PENDIENTE).count(),
            "url": reverse("admin:app_referenciametadatos_changelist") + "?tipo__exact=etiqueta&estado__exact=pendiente",
        })
    if has_model_perm(user, "view", AliasActor):
        external_tools.append({
            "label": "Alias profesionales",
            "description": "Listado global de nombres alternativos de actores (también editables desde cada perfil).",
            "count": AliasActor.objects.count(),
            "url": reverse("admin:app_aliasactor_changelist"),
        })
    if has_model_perm(user, "view", HuellaVideo):
        external_tools.append({
            "label": "Huellas y coincidencias de archivo",
            "description": "Hashes técnicos para detectar archivos duplicados entre videos.",
            "count": HuellaVideo.objects.count(),
            "url": reverse("admin:app_huellavideo_changelist") + "?coincidencia=si",
        })

    missing_duration = (
        Videos.objects.filter(duracion_segundos__isnull=True).count()
        if has_model_perm(user, "view", Videos) else 0
    )

    return render(request, "studio/advanced.html", {
        "theporndb_configured": theporndb_configured,
        "can_import_theporndb": can_import_theporndb,
        "theporndb_url": reverse("admin:app_referenciametadatos_importar") if can_import_theporndb else "",
        "external_tools": external_tools,
        "missing_duration": missing_duration,
    })
