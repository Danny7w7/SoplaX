import logging

from botocore.exceptions import BotoCoreError, ClientError
from django import forms
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin, UserAdmin
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, router, transaction
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.utils.decorators import method_decorator
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .ingest_models import huella_token_ingesta
from .models import Categoria, CredencialIngesta, Idioma, Postura, RedireccionCategoria, Usuario, Videos
from .sfw import sfw_active
from .verticales import marcar_vertical
from .video_markers import editor_marcadores, guardar_marcadores
from .video_previews import discard_preview_file, queue_video_preview
from .video_uploads import (
    VideoFileForm, VideoUploadForm, iniciar_revision_derechos, store_video_uploads,
    upload_error_response, upload_success_response, wants_upload_json,
)


logger = logging.getLogger(__name__)


class SuperuserOnlyAdmin:
    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(Usuario)
class UsuarioAdmin(SuperuserOnlyAdmin, UserAdmin):
    pass


class SoplaXGroupAdmin(SuperuserOnlyAdmin, GroupAdmin):
    pass


class CredencialIngestaForm(forms.ModelForm):
    token = forms.RegexField(
        r"\A[0-9a-f]{64}\Z", label="Token", widget=forms.PasswordInput,
        help_text="Genera 32 bytes aleatorios en formato hexadecimal y guarda el valor en tu gestor de secretos.",
    )

    class Meta:
        model = CredencialIngesta
        fields = ("nombre", "usuario", "activa", "token")

    def clean_usuario(self):
        user = self.cleaned_data["usuario"]
        if not user.is_staff or not user.is_active:
            raise forms.ValidationError("Selecciona una cuenta activa del equipo.")
        return user

    def clean_token(self):
        token = self.cleaned_data["token"]
        if CredencialIngesta.objects.filter(huella=huella_token_ingesta(token)).exists():
            raise forms.ValidationError("Ese token ya está registrado.")
        return token


@admin.register(CredencialIngesta)
class CredencialIngestaAdmin(SuperuserOnlyAdmin, admin.ModelAdmin):
    form = CredencialIngestaForm
    list_display = ("nombre", "usuario", "activa", "creada_en")
    list_filter = ("activa",)
    list_select_related = ("usuario",)
    search_fields = ("nombre", "usuario__username")
    raw_id_fields = ("usuario",)

    def get_fields(self, request, obj=None):
        return ("nombre", "usuario", "activa", "creada_en") if obj else ("nombre", "usuario", "activa", "token")

    def get_readonly_fields(self, request, obj=None):
        return ("usuario", "creada_en") if obj else ()

    @method_decorator(sensitive_post_parameters("token"))
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        return super().changeform_view(request, object_id, form_url, extra_context)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.huella = huella_token_ingesta(form.cleaned_data["token"])
        super().save_model(request, obj, form, change)


@admin.register(Categoria, Idioma, Postura)
class CatalogoVideoAdmin(admin.ModelAdmin):
    list_display = ("nombre",)
    search_fields = ("nombre",)


@admin.register(RedireccionCategoria)
class RedireccionCategoriaAdmin(admin.ModelAdmin):
    list_display = ("slug", "nombre", "destino", "creado_en")
    search_fields = ("slug", "nombre", "destino__nombre")
    raw_id_fields = ("destino",)


@admin.register(Videos)
class VideosAdmin(admin.ModelAdmin):
    form = VideoFileForm
    list_display = ("nombre", "es_premium", "idioma", "visitas")
    list_filter = ("es_premium", "categorias", "idioma", "posturas")
    search_fields = (
        "nombre",
        "descripcion",
        "categorias__nombre",
        "actores__nombre",
        "idioma__nombre",
        "posturas__nombre",
    )
    filter_horizontal = ("categorias", "actores", "posturas")

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        if sfw_active(request):
            # FileInput keeps uploads working without links to unprotected originals.
            for name in ("video", "miniatura", "preview"):
                if name in form.base_fields:
                    field = form.base_fields[name]
                    field.widget = forms.FileInput(attrs=field.widget.attrs)
        return form

    def get_readonly_fields(self, request, obj=None):
        readonly_fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            readonly_fields.append("es_premium")
        return readonly_fields

    def save_model(self, request, obj, form, change):
        if change:
            obj.save(update_fields=form.video_update_fields())
        else:
            super().save_model(request, obj, form, change)
        if not change or "video" in form.changed_data:
            using = router.db_for_write(self.model)
            iniciar_revision_derechos(obj, using=using)
            queue_video_preview(obj, using=using)
            replaced_preview = getattr(form, "replaced_preview_name", "")
            if change and replaced_preview:
                transaction.on_commit(lambda: discard_preview_file(replaced_preview, using=using), using=using)
        request._soplax_video_saved = True

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        # The form's categories are saved here, so the vertical tag goes after them.
        if getattr(form, "video_vertical", False):
            marcar_vertical(form.instance, using=router.db_for_write(self.model))

    def change_view(self, request, object_id, form_url="", extra_context=None):
        response = super().change_view(request, object_id, form_url, extra_context)
        if request.method == "POST" and wants_upload_json(request):
            if response.status_code in {302, 303} and getattr(request, "_soplax_video_saved", False):
                return upload_success_response(response["Location"])
            admin_form = getattr(response, "context_data", {}).get("adminform")
            if admin_form and admin_form.form.errors:
                return upload_error_response(admin_form.form)
        return response

    @method_decorator(require_http_methods(["GET", "HEAD", "POST"]))
    def add_view(self, request, form_url="", extra_context=None):
        if not self.has_add_permission(request):
            raise PermissionDenied

        request.current_app = self.admin_site.name
        form = VideoUploadForm(request.POST or None, request.FILES or None, initial=self.get_changeform_initial_data(request))
        valid = request.method == "POST" and form.is_valid()
        markers = editor_marcadores(request, form.instance)
        if request.method == "POST":
            if valid and (markers is None or not markers.is_bound or markers.is_valid()):
                video = form.save(commit=False)
                video.visitas = 0
                try:
                    with store_video_uploads(video), transaction.atomic(using=router.db_for_write(self.model)):
                        self.save_model(request, video, form, change=False)
                        self.save_related(request, form, [], change=False)
                        guardar_marcadores(markers, video)
                        self.log_addition(request, video, self.construct_change_message(request, form, [], add=True))
                except (DatabaseError, OSError, BotoCoreError, ClientError):
                    logger.exception("No se pudo guardar un video.")
                    form.add_error(None, "No se pudo guardar el video. Vuelve a intentarlo.")
                else:
                    if "_publish" not in request.POST:
                        response = self.response_add(request, video)
                        return upload_success_response(response.url) if wants_upload_json(request) else response
                    self.message_user(request, f"Se guardó «{video.nombre}» para revisión.", level="success")
                    response = redirect("admin:app_videos_add")
                    if wants_upload_json(request):
                        return upload_success_response(response.url)
                    return response
            if wants_upload_json(request):
                return upload_error_response(form, markers=markers)

        can_view_videos = self.has_view_or_change_permission(request)
        return TemplateResponse(
            request,
            "admin/video_upload.html",
            {
                "form": form,
                "markers": markers,
                "form_url": form_url,
                "can_view_videos": can_view_videos,
                **(extra_context or {}),
            },
        )


admin.site.unregister(Group)
admin.site.register(Group, SoplaXGroupAdmin)

from . import metadata_admin  # noqa: E402,F401
