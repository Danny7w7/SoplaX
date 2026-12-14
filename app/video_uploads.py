import logging
from io import BytesIO
from contextlib import contextmanager
from uuid import uuid4

from django import forms
from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.http import JsonResponse
from PIL import Image, ImageOps

from .models import DerechosVideo, EstadoRevision, Videos
from .verticales import marcar_vertical
from .video_durations import VideoDurationError, read_uploaded_video_probe
from .video_markers import guardar_marcadores
from .video_previews import queue_video_preview


logger = logging.getLogger(__name__)
MIB = 1024 * 1024
VIDEO_LIMIT_MIB = 1000
THUMBNAIL_LIMIT_MIB = 10
THUMBNAIL_MAX_SIDE = 4096
THUMBNAIL_FORMAT = "WEBP"
THUMBNAIL_INPUT_FORMATS = ("JPEG", "PNG", "WEBP")
THUMBNAIL_ACCEPT = "image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp"
THUMBNAIL_HELP = f"JPG, PNG o WebP · hasta {THUMBNAIL_LIMIT_MIB} MiB · se optimiza a WebP, hasta 960 × 540 px."
THUMBNAIL_SIZE = (960, 540)
WEBP_QUALITY = 82


def iniciar_revision_derechos(video, *, using):
    DerechosVideo.objects.using(using).update_or_create(video=video, defaults={
        "estado": EstadoRevision.PENDIENTE, "distribucion": False,
        "mayoria_edad": False, "consentimiento": False,
    })


def wants_upload_json(request):
    """Negotiate progress-enhanced uploads without changing ordinary form posts."""
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        and "application/json" in request.headers.get("Accept", "")
    )


def upload_errors(form, *, additional_forms=(), markers=None):
    errors = form.errors.get_json_data()
    if markers is not None and markers.is_bound:
        if markers.non_form_errors():
            errors.setdefault("__all__", []).extend(markers.non_form_errors().get_json_data())
        additional_forms = (*additional_forms, *(row for row in markers.forms if not row.cleaned_data.get("DELETE")))
    for additional in additional_forms:
        for name, messages in additional.errors.get_json_data().items():
            key = additional.add_prefix(name) if name != "__all__" else name
            errors.setdefault(key, []).extend(messages)
    return errors


def upload_error_response(form, *, additional_forms=(), markers=None):
    errors = upload_errors(form, additional_forms=additional_forms, markers=markers)
    response = JsonResponse({"ok": False, "errors": errors}, status=422)
    response["Cache-Control"] = "no-store"
    return response


def upload_success_response(redirect_url):
    response = JsonResponse({"ok": True, "redirect_url": redirect_url})
    response["Cache-Control"] = "no-store"
    return response


def guardar_video_cargado(form, marcadores, *, using):
    video = form.instance
    video.visitas = 0
    video.save(using=using)
    form.save_m2m()
    if form.video_vertical:
        marcar_vertical(video, using=using)
    guardar_marcadores(marcadores, video)
    iniciar_revision_derechos(video, using=using)
    queue_video_preview(video, using=using)


def upload_widget(accept, limit_mib):
    return forms.FileInput(
        attrs={
            "accept": accept,
            "data-max-bytes": limit_mib * MIB,
            "data-size-error": f"El archivo debe pesar como máximo {limit_mib} MiB.",
        }
    )


class VideoFileForm(forms.ModelForm):
    # Orientación del MP4 recién cargado: vertical si se reproduce más alto que ancho.
    video_vertical = False

    class Meta:
        model = Videos
        fields = "__all__"
        widgets = {"miniatura": upload_widget(THUMBNAIL_ACCEPT, THUMBNAIL_LIMIT_MIB)}
        help_texts = {"miniatura": THUMBNAIL_HELP}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        name = "duracion_original_segundos"
        if self.is_bound and self.instance.pk and name in self.fields and self.add_prefix(name) not in self.data:
            self.fields[name].disabled = True

    def clean_video(self):
        video = self.cleaned_data["video"]
        if isinstance(video, UploadedFile):
            video = validate_video_upload(video)
            try:
                probe = read_uploaded_video_probe(video)
            except VideoDurationError as error:
                raise forms.ValidationError(str(error), code="video_duration") from error
            self.instance.duracion_segundos, self.video_vertical = probe
            # La vista previa del MP4 anterior deja de servir; el trabajo en segundo plano crea la nueva.
            self.replaced_preview_name = self.instance.preview.name or ""
            self.instance.preview = ""
        return video

    def clean_miniatura(self):
        thumbnail = self.cleaned_data.get("miniatura")
        return validate_thumbnail_upload(thumbnail) if isinstance(thumbnail, UploadedFile) else thumbnail

    def video_update_fields(self):
        fields = {field.name for field in Videos._meta.concrete_fields if field.name in self.changed_data}
        if "video" in fields:
            fields.update({"duracion_segundos", "preview"})
        return fields


class VideoUploadForm(VideoFileForm):
    video = forms.FileField(
        label="Archivo de video",
        help_text=f"MP4 · hasta {VIDEO_LIMIT_MIB} MiB",
        widget=upload_widget(".mp4,video/mp4", VIDEO_LIMIT_MIB),
    )
    miniatura = forms.FileField(
        label="Miniatura",
        help_text=THUMBNAIL_HELP,
        widget=upload_widget(THUMBNAIL_ACCEPT, THUMBNAIL_LIMIT_MIB),
    )

    class Meta:
        model = Videos
        fields = (
            "nombre",
            "descripcion",
            "es_premium",
            "video",
            "miniatura",
            "idioma",
            "categorias",
            "actores",
            "posturas",
            "estudio",
            "fecha_estreno",
            "duracion_original_segundos",
        )
        labels = {"nombre": "Título", "descripcion": "Descripción", "es_premium": "Contenido premium"}
        help_texts = {
            "es_premium": "Las miniaturas se guardan en una carpeta separada según este valor."
        }
        widgets = {
            "nombre": forms.TextInput(attrs={"autocomplete": "off"}),
            "descripcion": forms.Textarea(attrs={"class": "input", "rows": 5}),
            "idioma": forms.Select(attrs={"class": "input"}),
            "categorias": forms.SelectMultiple(attrs={"class": "input", "size": 4}),
            "actores": forms.SelectMultiple(attrs={"class": "input", "size": 4}),
            "posturas": forms.SelectMultiple(attrs={"class": "input", "size": 4}),
            "estudio": forms.Select(attrs={"class": "input"}),
            "fecha_estreno": forms.DateInput(attrs={"class": "input", "type": "date"}, format="%Y-%m-%d"),
            "duracion_original_segundos": forms.NumberInput(attrs={"class": "input"}),
        }


class VideoManagementForm(VideoUploadForm):
    """Edit video metadata and optionally replace either stored asset."""

    video = forms.FileField(
        label="Archivo de video",
        required=False,
        help_text=f"MP4 · hasta {VIDEO_LIMIT_MIB} MiB · Déjalo vacío para conservar el actual.",
        widget=upload_widget(".mp4,video/mp4", VIDEO_LIMIT_MIB),
    )
    miniatura = forms.FileField(
        label="Miniatura",
        required=False,
        help_text=f"{THUMBNAIL_HELP} Déjala vacía para conservar la actual.",
        widget=upload_widget(THUMBNAIL_ACCEPT, THUMBNAIL_LIMIT_MIB),
    )

    class Meta(VideoUploadForm.Meta):
        fields = (*VideoUploadForm.Meta.fields[:2], "nombre_es", "descripcion_es", *VideoUploadForm.Meta.fields[2:])
        labels = {**VideoUploadForm.Meta.labels, "nombre_es": "Título en español", "descripcion_es": "Descripción en español"}
        help_texts = {
            **VideoUploadForm.Meta.help_texts,
            "nombre_es": "Se muestra en /es/. Vacío: se usa el título en inglés.",
            "descripcion_es": "Se muestra en /es/. Vacía: se usa la descripción en inglés.",
        }
        widgets = {
            **VideoUploadForm.Meta.widgets,
            "nombre_es": forms.TextInput(attrs={"autocomplete": "off"}),
            "descripcion_es": forms.Textarea(attrs={"class": "input", "rows": 5}),
        }

    def clean_miniatura(self):
        upload = self.files.get(self.add_prefix("miniatura"))
        return validate_thumbnail_upload(upload) if upload else self.instance.miniatura


def validate_video_upload(upload):
    if upload.size > VIDEO_LIMIT_MIB * MIB:
        raise forms.ValidationError(f"El video debe pesar como máximo {VIDEO_LIMIT_MIB} MiB.")
    header = upload.read(16)
    box_size = int.from_bytes(header[:4], "big")
    if (
        not upload.name.lower().endswith(".mp4")
        or len(header) != 16
        or header[4:8] != b"ftyp"
        or header[8:12] == b"qt  "
        or not 16 <= box_size <= upload.size
    ):
        raise forms.ValidationError("Selecciona un archivo de video MP4 válido.")
    upload.seek(0)
    upload.name = f"{uuid4().hex}.mp4"
    upload.content_type = "video/mp4"
    return upload


def validate_thumbnail_upload(upload):
    if upload.size > THUMBNAIL_LIMIT_MIB * MIB:
        raise forms.ValidationError(f"La miniatura debe pesar como máximo {THUMBNAIL_LIMIT_MIB} MiB.")
    try:
        with Image.open(upload, formats=THUMBNAIL_INPUT_FORMATS) as image:
            if max(image.size) > THUMBNAIL_MAX_SIDE:
                raise forms.ValidationError(f"Usa una imagen de hasta {THUMBNAIL_MAX_SIDE} píxeles por lado.")
            if getattr(image, "is_animated", False):
                raise forms.ValidationError("Selecciona una imagen estática para la miniatura.")
            image.load()
            content = _encode_thumbnail_webp(image)
    except (Image.DecompressionBombError, OSError, SyntaxError, ValueError) as error:
        raise forms.ValidationError("Selecciona una miniatura JPG, PNG o WebP válida.") from error
    return SimpleUploadedFile("miniatura.webp", content, content_type="image/webp")


def _encode_thumbnail_webp(image):
    mode = "RGBA" if image.has_transparency_data else "RGB"
    with ImageOps.exif_transpose(image) as oriented, oriented.convert(mode) as thumbnail:
        thumbnail.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
        with BytesIO() as output:
            thumbnail.save(output, THUMBNAIL_FORMAT, quality=WEBP_QUALITY, method=6)
            return output.getvalue()


def thumbnail_webp_content(content):
    """Return valid, static WebP bytes, converting legacy image formats as needed."""
    try:
        with Image.open(BytesIO(content)) as image:
            if getattr(image, "is_animated", False):
                raise ValueError("La miniatura es animada.")
            if image.format == THUMBNAIL_FORMAT:
                image.load()
                return content

            return _encode_thumbnail_webp(image)
    except (Image.DecompressionBombError, OSError, SyntaxError, ValueError) as error:
        raise ValueError("No se pudo leer la miniatura como una imagen válida.") from error


@contextmanager
def store_video_uploads(video, fields=("video", "miniatura")):
    saved = []
    try:
        for field_name in fields:
            asset = getattr(video, field_name)
            upload = asset.file
            name = asset.field.generate_filename(video, upload.name)
            if field_name == "miniatura":
                name = asset.storage.get_available_name(name, max_length=asset.field.max_length)
            if asset.storage.exists(name):
                raise OSError("La clave generada para la carga ya existe.")
            # Track the key before writing in case storage fails after receiving the file.
            saved.append((asset.storage, name))
            stored_name = asset.storage.save(name, upload, max_length=asset.field.max_length)
            saved[-1] = (asset.storage, stored_name)
            setattr(video, asset.field.attname, stored_name)
        yield
    except Exception:
        for storage, name in reversed(saved):
            try:
                storage.delete(name)
            except Exception:
                logger.exception("No se pudo eliminar el archivo %s de una carga incompleta.", name)
        raise
