import json
import os
from contextlib import nullcontext
from hashlib import sha256
from io import StringIO

from django import forms
from django.contrib import admin, messages
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import UploadedFile
from django.core.management.base import CommandError
from django.db import DatabaseError, transaction
from django.db.models import Exists, OuterRef
from django.http import FileResponse, Http404
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_GET

from .metadata_import import plan_import
from .metadata_models import nombre_normalizado
from .models import (
    Actor, AliasActor, DerechosVideo, EstadoRevision, Estudio, HuellaVideo, MarcadorVideo,
    RecursoMetadato, ReferenciaMetadatos, Videos,
)
from .sfw import sfw_active
from .theporndb import ThePornDBError, read_scene
from .video_uploads import store_video_uploads, validate_thumbnail_upload, validate_video_upload


class AliasInline(admin.TabularInline):
    model = AliasActor
    extra = 0
    fields = ("nombre", "estado", "estudio", "proveedor", "identificador")


class FusionActorForm(forms.Form):
    destino = forms.ModelChoiceField(queryset=Actor.objects.none(), label="Perfil que se conservará")
    confirmar = forms.BooleanField(label="Confirmo que ambos registros corresponden a la misma persona")

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["destino"].queryset = Actor.objects.exclude(pk=actor.pk).exclude(estado=EstadoRevision.RETIRADO)


@admin.register(Actor)
class ActorAdmin(admin.ModelAdmin):
    list_display = ("nombre", "estado", "inicio_carrera", "fin_carrera")
    list_filter = ("estado",)
    search_fields = ("nombre", "alias_profesionales__nombre")
    readonly_fields = ("creado_en", "actualizado_en")
    inlines = (AliasInline,)

    def get_readonly_fields(self, request, obj=None):
        if request.user.is_superuser and obj and obj.estado != EstadoRevision.RETIRADO:
            return (*self.readonly_fields, "fusion")
        return self.readonly_fields

    @admin.display(description="Perfiles duplicados")
    def fusion(self, obj):
        return format_html('<a href="{}">Fusionar perfiles</a>', reverse("admin:app_actor_fusionar", args=[obj.pk]))

    def get_urls(self):
        return [
            path("<int:pk>/fusionar/", self.admin_site.admin_view(self.fusionar), name="app_actor_fusionar"),
            *super().get_urls(),
        ]

    def fusionar(self, request, pk):
        if not request.user.is_superuser:
            raise PermissionDenied
        actor = self.get_object(request, str(pk))
        if not actor or actor.estado == EstadoRevision.RETIRADO:
            raise Http404
        form = FusionActorForm(request.POST or None, actor=actor)
        if request.method == "POST" and form.is_valid():
            destino_pk = form.cleaned_data["destino"].pk
            try:
                with transaction.atomic():
                    profiles = Actor.objects.select_for_update().filter(pk__in=(pk, destino_pk)).order_by("pk").in_bulk()
                    source, target = profiles.get(pk), profiles.get(destino_pk)
                    if not source or not target or EstadoRevision.RETIRADO in (source.estado, target.estado):
                        raise CommandError("Los perfiles cambiaron. Revisa la selección.")
                    through = Videos.actores.through
                    video_ids = through.objects.filter(actor=source).values_list("videos_id", flat=True)
                    through.objects.bulk_create(
                        (through(videos_id=video_id, actor=target) for video_id in video_ids),
                        batch_size=500, ignore_conflicts=True,
                    )
                    through.objects.filter(actor=source).delete()
                    keys = set(target.alias_profesionales.values_list("normalizado", flat=True))
                    keys.add(nombre_normalizado(target.nombre))
                    source.alias_profesionales.exclude(normalizado__in=keys).update(actor=target)
                    name_key = nombre_normalizado(source.nombre)
                    if name_key and name_key not in keys:
                        AliasActor.objects.get_or_create(
                            actor=target, normalizado=name_key,
                            defaults={"nombre": source.nombre, "estado": EstadoRevision.APROBADO},
                        )
                    source.referencias_metadatos.update(actor=target)
                    source.recursos_metadatos.update(actor=target)
                    source.estado = EstadoRevision.RETIRADO
                    source.save(update_fields=["estado", "actualizado_en"])
                    self.log_change(request, source, f"Perfil retirado tras fusionarlo con el actor {target.pk}.")
                    self.log_change(request, target, f"Se incorporaron vínculos del actor {source.pk}.")
            except (DatabaseError, CommandError):
                form.add_error(None, "La fusión se revirtió. Vuelve a verificar los perfiles.")
            else:
                self.message_user(request, "Se fusionaron los vínculos y se retiró el perfil duplicado.")
                return redirect("admin:app_actor_change", target.pk)
        return TemplateResponse(request, "admin/metadatos_form.html", {
            **self.admin_site.each_context(request), "title": f"Fusionar «{actor.nombre}»", "form": form,
            "submit_label": "Fusionar perfiles", "cancel_url": reverse("admin:app_actor_change", args=[pk]),
        })


@admin.register(AliasActor)
class AliasActorAdmin(admin.ModelAdmin):
    list_display = ("nombre", "actor", "estado", "estudio", "proveedor")
    list_filter = ("estado", "proveedor")
    search_fields = ("nombre", "normalizado", "actor__nombre", "identificador")
    list_select_related = ("actor", "estudio")


@admin.register(Estudio)
class EstudioAdmin(admin.ModelAdmin):
    list_display = ("nombre", "red", "superior", "estado")
    list_filter = ("estado", "red")
    list_select_related = ("red", "superior")
    search_fields = ("nombre", "nombre_corto", "referencias_metadatos__identificador")


class ConsultaMetadatosForm(forms.Form):
    video = forms.IntegerField(min_value=1, label="ID del video en SoplaX")
    titulo = forms.CharField(max_length=100, label="Título actual exacto")
    escena = forms.UUIDField(label="UUID de la escena en ThePornDB")
    completar = forms.BooleanField(required=False, label="Completar campos locales vacíos")


@admin.register(ReferenciaMetadatos)
class ReferenciaMetadatosAdmin(admin.ModelAdmin):
    list_display = ("nombre", "tipo", "proveedor", "estado", "actualizado_en")
    list_filter = ("tipo", "proveedor", "estado")
    search_fields = ("nombre", "identificador", "video__nombre", "actor__nombre", "estudio__nombre")
    readonly_fields = ("proveedor", "tipo", "identificador", "nombre", "video", "actor", "estudio",
                       "actualizado_en", "origen")
    fields = ("proveedor", "tipo", "identificador", "nombre", "video", "actor", "estudio",
              "categoria", "postura", "estado", "actualizado_en", "origen")

    def has_add_permission(self, request):
        return False

    def get_urls(self):
        return [
            path("importar/", self.admin_site.admin_view(self.importar), name="app_referenciametadatos_importar"),
            *super().get_urls(),
        ]

    def importar(self, request):
        if not self.has_change_permission(request) or not request.user.has_perm("app.change_videos"):
            raise PermissionDenied
        form = ConsultaMetadatosForm(request.POST or None, initial=request.GET)
        proposed, approval = [], ""
        if request.method == "POST" and form.is_valid():
            data = form.cleaned_data
            apply = "aplicar" in request.POST
            try:
                signature = None
                if apply:
                    signature = signing.loads(request.POST.get("confirmacion", ""), salt="soplax.metadatos", max_age=600)
                scene = read_scene(data["escena"], token=os.getenv("THEPORNDB_API_TOKEN", ""))
                digest = sha256(json.dumps(scene, sort_keys=True).encode()).hexdigest()
                target = (scene, data["video"], data["titulo"])
                with transaction.atomic() if apply else nullcontext():
                    plan = plan_import(*target, lock=apply, complete=data["completar"])
                    output = StringIO()
                    plan.report(output, applied=False)
                    proposed = output.getvalue().splitlines()
                    current = [request.user.pk, data["video"], data["titulo"], data["completar"],
                               digest, sha256(output.getvalue().encode()).hexdigest()]
                    if apply:
                        if signature != current:
                            raise CommandError("El plan cambió. Genera otra simulación antes de aplicar.")
                        plan.apply()
                        video = Videos.objects.get(pk=data["video"])
                        if plan.records or plan.relations:
                            self.log_change(request, video, f"Importación {scene['proveedor']}. {plan.summary()}")
                        self.message_user(request, plan.summary())
                        return redirect("admin:app_referenciametadatos_changelist")
                    approval = signing.dumps(current, salt="soplax.metadatos")
            except signing.BadSignature:
                form.add_error(None, "La simulación expiró. Genera un plan nuevo.")
            except (ThePornDBError, CommandError) as error:
                form.add_error(None, str(error))
            except DatabaseError:
                form.add_error(None, "La operación se revirtió. Verifica la base y repite la simulación.")
        return TemplateResponse(request, "admin/metadatos_form.html", {
            **self.admin_site.each_context(request), "title": "Importar desde ThePornDB", "form": form,
            "submit_label": "Simular", "proposed": proposed, "approval": approval,
            "cancel_url": reverse("admin:app_referenciametadatos_changelist"),
        })

    def get_fields(self, request, obj=None):
        fields = super().get_fields(request, obj)
        if obj and obj.tipo != ReferenciaMetadatos.Tipo.ETIQUETA:
            return tuple(name for name in fields if name not in ("categoria", "postura"))
        return fields

    @admin.display(description="Datos de la fuente")
    def origen(self, obj):
        return format_html("<pre>{}</pre>", json.dumps(obj.datos, ensure_ascii=False, indent=2))


@admin.register(MarcadorVideo)
class MarcadorVideoAdmin(admin.ModelAdmin):
    list_display = ("titulo", "video", "inicio", "fin", "estado", "version")
    list_filter = ("estado",)
    list_select_related = ("video",)
    search_fields = ("titulo", "video__nombre", "identificador")
    raw_id_fields = ("video", "referencia")
    readonly_fields = ("archivo_validado",)

    @admin.display(description="Archivo")
    def version(self, obj):
        if obj.estado == EstadoRevision.APROBADO:
            return "Validado" if obj.archivo_validado == obj.video.video.name else "Pendiente por reemplazo"
        return "Por revisar"


class RecursoMetadatoForm(forms.ModelForm):
    class Meta:
        model = RecursoMetadato
        fields = "__all__"

    def clean_archivo(self):
        file = self.cleaned_data["archivo"]
        if not isinstance(file, UploadedFile):
            return file
        if self.data.get("tipo") == RecursoMetadato.Tipo.TRAILER:
            return validate_video_upload(file)
        return validate_thumbnail_upload(file)


@admin.register(RecursoMetadato)
class RecursoMetadatoAdmin(admin.ModelAdmin):
    form = RecursoMetadatoForm
    list_display = ("tipo", "actor", "video", "estudio", "estado")
    list_filter = ("tipo", "estado", "referencia__proveedor")
    list_select_related = ("actor", "video", "estudio")
    search_fields = ("actor__nombre", "video__nombre", "estudio__nombre", "url_origen")
    raw_id_fields = ("video", "actor", "estudio", "referencia")

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        field = form.base_fields.get("archivo")
        if sfw_active(request) and field:
            field.widget = forms.FileInput()
        return form


class OtrasCoincidencias(admin.SimpleListFilter):
    title = "Coincidencias de archivo"
    parameter_name = "coincidencia"

    def lookups(self, request, model_admin):
        return (("si", "En otros videos"),)

    def queryset(self, request, queryset):
        if self.value() != "si":
            return queryset
        others = HuellaVideo.objects.filter(
            algoritmo=OuterRef("algoritmo"), valor=OuterRef("valor"),
        ).exclude(video=OuterRef("video"))
        return queryset.filter(Exists(others))


@admin.register(HuellaVideo)
class HuellaVideoAdmin(admin.ModelAdmin):
    list_display = ("video", "algoritmo", "duracion_segundos", "referencia")
    list_filter = ("algoritmo", OtrasCoincidencias)
    list_select_related = ("video", "referencia")
    search_fields = ("video__nombre", "valor")
    raw_id_fields = ("video", "referencia")


class DerechosVideoForm(forms.ModelForm):
    class Meta:
        model = DerechosVideo
        fields = "__all__"
        widgets = {"evidencia": forms.FileInput(attrs={"accept": "application/pdf, .pdf"})}

    def clean_evidencia(self):
        file = self.cleaned_data["evidencia"]
        if isinstance(file, UploadedFile):
            if file.size > 10 * 1024 * 1024 or file.read(5) != b"%PDF-":
                raise forms.ValidationError("Selecciona un PDF de hasta 10 MiB.")
            file.seek(0)
            file.content_type = "application/pdf"
        return file


@admin.register(DerechosVideo)
class DerechosVideoAdmin(admin.ModelAdmin):
    form = DerechosVideoForm
    list_display = ("video", "estado", "distribucion", "mayoria_edad", "consentimiento", "vence")
    list_filter = ("estado", "distribucion", "mayoria_edad", "consentimiento")
    list_select_related = ("video",)
    search_fields = ("video__nombre",)
    raw_id_fields = ("video",)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        read_only = ("video",) if obj else ()
        return (*read_only, "archivo_privado") if obj and self.has_change_permission(request, obj) else read_only

    def get_fields(self, request, obj=None):
        fields = super().get_fields(request, obj)
        if not self.has_change_permission(request, obj):
            return tuple(name for name in fields if name not in ("evidencia", "referencia_privada"))
        return fields

    @admin.display(description="Evidencia")
    def archivo_privado(self, obj):
        if not obj.evidencia:
            return "Expediente sin archivo adjunto"
        return format_html(
            '<a href="{}">Descargar PDF privado</a>',
            reverse("admin:app_derechosvideo_evidencia", args=[obj.pk]),
        )

    def get_urls(self):
        return [
            path("<int:pk>/evidencia/", self.admin_site.admin_view(require_GET(self.descargar_evidencia)),
                 name="app_derechosvideo_evidencia"),
            *super().get_urls(),
        ]

    def descargar_evidencia(self, request, pk):
        if not self.has_change_permission(request):
            raise PermissionDenied
        obj = self.get_object(request, str(pk))
        if not obj or not obj.evidencia:
            raise Http404
        try:
            file = obj.evidencia.open("rb")
        except FileNotFoundError as error:
            raise Http404 from error
        try:
            self.log_change(request, obj, "Descarga de evidencia privada.")
        except Exception:
            file.close()
            raise
        response = FileResponse(file, as_attachment=True, filename="evidencia.pdf", content_type="application/pdf")
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def save_model(self, request, obj, form, change):
        fields = ("evidencia",) if isinstance(form.cleaned_data.get("evidencia"), UploadedFile) else ()
        with store_video_uploads(obj, fields=fields):
            super().save_model(request, obj, form, change)
            if obj.estado == EstadoRevision.APROBADO:
                Videos.objects.filter(pk=obj.video_id, fecha_publicacion__isnull=True).update(
                    fecha_publicacion=timezone.now(),
                )
