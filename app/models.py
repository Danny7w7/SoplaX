from pathlib import PurePosixPath

from django.contrib.auth.models import AbstractUser
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify


def normalize_account_email(email):
    return (email or "").strip().lower()


class Usuario(AbstractUser):
    email = models.EmailField("email address", unique=True, blank=True, null=True)

    def clean(self):
        super().clean()
        self.email = normalize_account_email(self.email) or None

    def save(self, *args, **kwargs):
        self.email = normalize_account_email(self.email) or None
        return super().save(*args, **kwargs)


class RegistroPendiente(models.Model):
    token_hash = models.CharField(max_length=64, primary_key=True, editable=False)
    email = models.EmailField()
    expires_at = models.DateTimeField(db_index=True)


class ElementoCatalogo(models.Model):
    nombre = models.CharField(max_length=100, unique=True)

    class Meta:
        abstract = True
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class Categoria(ElementoCatalogo):
    class Meta(ElementoCatalogo.Meta):
        verbose_name = "categoría"
        verbose_name_plural = "categorías"


class EstadoRevision(models.TextChoices):
    PENDIENTE = "pendiente", "Pendiente"
    APROBADO = "aprobado", "Aprobado"
    RECHAZADO = "rechazado", "Rechazado"
    RETIRADO = "retirado", "Retirado"


class Actor(ElementoCatalogo):
    biografia = models.TextField(blank=True)
    inicio_carrera = models.PositiveSmallIntegerField(null=True, blank=True)
    fin_carrera = models.PositiveSmallIntegerField(null=True, blank=True)
    estado = models.CharField(max_length=12, choices=EstadoRevision, default=EstadoRevision.PENDIENTE, db_index=True)
    creado_en = models.DateTimeField(auto_now_add=True, null=True)
    actualizado_en = models.DateTimeField(auto_now=True, null=True)

    class Meta(ElementoCatalogo.Meta):
        verbose_name_plural = "actores"

    def get_absolute_url(self):
        return reverse("actor_detail", kwargs={"slug": slugify(self.nombre) or "actor", "id": self.pk})


class Idioma(ElementoCatalogo):
    pass


class Postura(ElementoCatalogo):
    pass


def miniatura_directory(es_premium):
    segment = "Premium" if es_premium else "NoPremium"
    return f"upload/Miniaturas/{segment}"


def miniatura_upload_to(instance, filename):
    directory = miniatura_directory(instance.es_premium)
    extension = PurePosixPath(filename).suffix.lower()
    stem = slugify(instance.nombre.replace("_", "-")) or "video"
    available = instance._meta.get_field("miniatura").max_length - len(directory) - len(extension) - 1
    return f"{directory}/{stem[:available].rstrip('-')}{extension}"


class VideosQuerySet(models.QuerySet):
    def publicos(self):
        return self.filter(
            Q(derechos__isnull=True) |
            Q(derechos__estado=EstadoRevision.APROBADO, derechos__distribucion=True,
              derechos__mayoria_edad=True, derechos__consentimiento=True, derechos__restricciones="")
            & (Q(derechos__vence__isnull=True) | Q(derechos__vence__gte=timezone.localdate()))
            & (~Q(derechos__referencia_privada="") | ~Q(derechos__evidencia=""))
        )


class Videos(models.Model):
    nombre = models.CharField(max_length=100, null=False)
    titulo_original = models.CharField(
        "título original", max_length=255, null=True, blank=True,
        help_text="Título con el que se publicó originalmente.",
    )
    descripcion = models.CharField(max_length=1000, null=False)
    es_premium = models.BooleanField(default=True, verbose_name="contenido premium")
    miniatura = models.FileField(upload_to=miniatura_upload_to)
    video = models.FileField(upload_to='upload/videos')
    duracion_segundos = models.PositiveIntegerField(null=True, blank=True, editable=False)
    duracion_original_segundos = models.PositiveIntegerField(
        "duración original (segundos)", null=True, blank=True, validators=[MinValueValidator(1)],
        help_text="Duración declarada para el lanzamiento original.",
    )
    preview = models.FileField(upload_to="upload/previews", blank=True, editable=False, verbose_name="vista previa")
    visitas = models.IntegerField("aperturas históricas")
    categorias = models.ManyToManyField(Categoria, blank=True, related_name="videos", verbose_name="categorías")
    actores = models.ManyToManyField(Actor, blank=True, related_name="videos")
    idioma = models.ForeignKey(Idioma, on_delete=models.SET_NULL, null=True, blank=True, related_name="videos")
    posturas = models.ManyToManyField(Postura, blank=True, related_name="videos")
    estudio = models.ForeignKey("Estudio", on_delete=models.SET_NULL, null=True, blank=True, related_name="videos")
    fecha_estreno = models.DateField(null=True, blank=True)
    fecha_publicacion = models.DateTimeField(null=True, blank=True, editable=False)

    objects = VideosQuerySet.as_manager()

    class Meta:
        verbose_name = "video"
        verbose_name_plural = "videos"

    def get_absolute_url(self):
        slug = slugify(self.nombre.replace("_", "-")) or "video"
        return reverse("video_detail", kwargs={"slug": slug, "id": self.pk})


class ReproduccionesDiarias(models.Model):
    video = models.ForeignKey(Videos, on_delete=models.CASCADE)
    dia = models.DateField(db_index=True)
    total = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("video", "dia"), name="reproducciones_video_dia_unico"),
        ]


class IntentoReproduccion(models.Model):
    id = models.UUIDField(primary_key=True, editable=False)
    vence = models.DateTimeField(db_index=True)


# Keep the app label and migrations consistent with the existing Studio models.
from .metadata_models import (  # noqa: E402,F401
    AliasActor, DerechosVideo, Estudio, HuellaVideo, MarcadorVideo, RecursoMetadato, ReferenciaMetadatos,
)
from .seo_models import SEOChangeLog, SEOOverride, SEOSettings, SEOTemplate  # noqa: E402,F401
