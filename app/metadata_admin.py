import json
import os
from contextlib import nullcontext
from hashlib import sha256
from io import StringIO

from django import forms
from django.contrib import admin, messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.core.management.base import CommandError
from django.db import DatabaseError, transaction
from django.db.models import Exists, OuterRef
from django.http import FileResponse, Http404
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_GET, require_http_methods

from .metadata_import import plan_actor_source, plan_import
from .metadata_models import nombre_normalizado
from .models import (
    Actor, AliasActor, DerechosVideo, EstadoRevision, Estudio, HuellaVideo, MarcadorVideo,
    RecursoMetadato, ReferenciaMetadatos, Videos,
)
from .sfw import sfw_active
from .theporndb import PROVEEDOR, ThePornDBError, fetch_portrait, read_performer, read_scene, search_performers
from .video_uploads import MIB, THUMBNAIL_LIMIT_MIB, store_video_uploads, validate_thumbnail_upload, validate_video_upload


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


class BuscarActorFuenteForm(forms.Form):
    nombre = forms.CharField(max_length=100, label="Nombre artístico")


class SeleccionarActorFuenteForm(forms.Form):
    identificador = forms.UUIDField(label="UUID del perfil en ThePornDB")


@admin.register(Actor)
class ActorAdmin(admin.ModelAdmin):
    list_display = ("nombre", "estado", "genero", "inicio_carrera", "fin_carrera")
    list_filter = ("estado", "genero")
    search_fields = ("nombre", "alias_profesionales__nombre")
    readonly_fields = ("creado_en", "actualizado_en")
    inlines = (AliasInline,)
    actions = ("publicar_fichas_basicas",)

    def view_on_site(self, obj):
        if obj.estado == EstadoRevision.APROBADO:
            return obj.get_absolute_url()

    @admin.action(description="Publicar fichas básicas de actores con videos públicos", permissions=["change"])
    def publicar_fichas_basicas(self, request, queryset):
        public_videos = Videos.objects.publicos().exclude(video="").filter(actores=OuterRef("pk"))
        with transaction.atomic():
            actors = list(Actor.objects.select_for_update().filter(
                Exists(public_videos), pk__in=queryset.order_by().values("pk"), estado=EstadoRevision.PENDIENTE,
                biografia="", inicio_carrera__isnull=True, fin_carrera__isnull=True,
            ).order_by("pk"))
            for actor in actors:
                actor.estado = EstadoRevision.APROBADO
                actor.save(update_fields=["estado", "actualizado_en"])
                self.log_change(request, actor, "Se publicó la ficha básica con sus videos de SoplaX.")
        if actors:
            self.message_user(request, f"Fichas básicas publicadas: {len(actors)}.", messages.SUCCESS)
        else:
            self.message_user(request, "La selección no contiene fichas básicas pendientes con videos públicos.", messages.WARNING)

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        proposal = request.GET.get("propuesta")
        if (request.method != "GET" or not proposal or not obj or not self.has_change_permission(request, obj)
                or not request.user.has_perm("app.change_referenciametadatos")):
            return form
        try:
            identifier = forms.IntegerField(min_value=1, max_value=2**63 - 1).clean(proposal)
        except ValidationError:
            return form
        source = obj.referencias_metadatos.filter(pk=identifier, proveedor=PROVEEDOR).exclude(
            estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO),
        ).first()
        if source is None:
            return form
        initial = {field: source.datos[field] for field in ("biografia", "inicio_carrera", "fin_carrera", "genero")
                   if field in form.base_fields and not getattr(obj, field) and source.datos.get(field)}

        class PerfilConPropuestaForm(form):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.initial.update(initial)

        return PerfilConPropuestaForm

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
            path("<int:pk>/theporndb/", self.admin_site.admin_view(require_http_methods(["GET", "POST"])(self.theporndb)),
                 name="app_actor_theporndb"),
            *super().get_urls(),
        ]

    def theporndb(self, request, pk):
        actor = self.get_object(request, str(pk))
        if not actor or actor.estado == EstadoRevision.RETIRADO:
            raise Http404
        if not self.has_change_permission(request, actor) or not request.user.has_perm("app.change_referenciametadatos"):
            raise PermissionDenied

        search = request.method == "POST" and "buscar" in request.POST
        select = request.method == "POST" and not search
        search_form = BuscarActorFuenteForm(request.POST if search else None, initial={"nombre": actor.nombre})
        select_form = SeleccionarActorFuenteForm(request.POST if select else None)
        token = os.getenv("THEPORNDB_API_TOKEN", "")
        results = None
        if search and search_form.is_valid():
            try:
                results = search_performers(search_form.cleaned_data["nombre"], token=token)
            except ThePornDBError as error:
                search_form.add_error(None, str(error))
        if select and select_form.is_valid():
            try:
                performer = read_performer(select_form.cleaned_data["identificador"], token=token)
                with transaction.atomic():
                    plan = plan_actor_source(actor, performer, provider=PROVEEDOR)
                    plan.apply()
                    if plan.records:
                        self.log_change(request, actor, f"Propuesta de ThePornDB guardada. {plan.summary()}")
            except (ThePornDBError, CommandError) as error:
                select_form.add_error(None, str(error))
            except (Actor.DoesNotExist, DatabaseError):
                select_form.add_error(None, "La operación se revirtió. Vuelve a revisar el perfil.")
            else:
                self.message_user(request, "Propuesta guardada para revisión." if plan.records else "La propuesta está al día.")
                return redirect("admin:app_actor_theporndb", pk)

        sources = actor.referencias_metadatos.filter(proveedor=PROVEEDOR, tipo=ReferenciaMetadatos.Tipo.ACTOR).exclude(
            estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO),
        )
        portraits = actor.recursos_metadatos.filter(referencia__in=sources, tipo=RecursoMetadato.Tipo.RETRATO)
        return TemplateResponse(request, "admin/app/actor/theporndb.html", {
            **self.admin_site.each_context(request), "title": f"ThePornDB · {actor.nombre}",
            "actor": actor, "sources": sources, "portraits": portraits,
            "search_form": search_form, "select_form": select_form, "results": results,
        })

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
    auto_aprobar = forms.BooleanField(
        required=False,
        label="Crear categorías nuevas y aprobar metadatos y marcadores automáticamente",
    )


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
                    plan = plan_import(
                        *target, lock=apply, complete=data["completar"], auto_approve=data["auto_aprobar"]
                    )
                    output = StringIO()
                    plan.report(output, applied=False)
                    proposed = output.getvalue().splitlines()
                    current = [request.user.pk, data["video"], data["titulo"], data["completar"],
                               data["auto_aprobar"], digest, sha256(output.getvalue().encode()).hexdigest()]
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


def puede_copiar_retrato(resource):
    return bool(resource and resource.pk and resource.actor_id and resource.referencia_id
                and resource.tipo == RecursoMetadato.Tipo.RETRATO and resource.url_origen and not resource.archivo
                and resource.estado == EstadoRevision.PENDIENTE and resource.referencia.proveedor == PROVEEDOR)


class RecursoMetadatoForm(forms.ModelForm):
    copiar_retrato = forms.BooleanField(
        label="Copiar el retrato de ThePornDB al almacenamiento de SoplaX", required=False,
        help_text="Selecciona Aprobado e indica la autorización de uso para guardar una copia.",
    )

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

    def clean(self):
        data = super().clean()
        if not data.get("copiar_retrato") or self.errors:
            return data
        resource = self.instance
        if (not puede_copiar_retrato(resource) or data.get("url_origen") != resource.url_origen
                or data.get("actor") != resource.actor or data.get("referencia") != resource.referencia
                or data.get("tipo") != resource.tipo or data.get("video") or data.get("estudio")):
            self.add_error("copiar_retrato", "Conserva el retrato original y su referencia para copiarlo.")
        elif data.get("estado") != EstadoRevision.APROBADO or not data.get("autorizacion"):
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


@admin.register(RecursoMetadato)
class RecursoMetadatoAdmin(admin.ModelAdmin):
    form = RecursoMetadatoForm
    list_display = ("tipo", "actor", "video", "estudio", "estado")
    list_filter = ("tipo", "estado", "referencia__proveedor")
    list_select_related = ("actor", "video", "estudio")
    search_fields = ("actor__nombre", "video__nombre", "estudio__nombre", "url_origen")
    raw_id_fields = ("video", "actor", "estudio", "referencia")

    def get_fields(self, request, obj=None):
        fields = super().get_fields(request, obj)
        return fields if puede_copiar_retrato(obj) else [field for field in fields if field != "copiar_retrato"]

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        field = form.base_fields.get("archivo")
        if sfw_active(request) and field:
            field.widget = forms.FileInput()
        return form

    def save_model(self, request, obj, form, change):
        fields = ("archivo",) if isinstance(form.cleaned_data.get("archivo"), UploadedFile) else ()
        with store_video_uploads(obj, fields=fields):
            super().save_model(request, obj, form, change)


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
