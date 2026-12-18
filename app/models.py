from pathlib import PurePosixPath

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.files.storage import default_storage, storages
from django.core.signals import setting_changed
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import LazyObject, empty
from django.utils.text import slugify
from django.utils.translation import get_language


class PublicMediaStorage(LazyObject):
    """Uses the public CDN storage when configured, otherwise falls back to default_storage."""

    def _setup(self):
        if "public_media" in settings.STORAGES:
            self._wrapped = storages["public_media"]
        else:
            self._wrapped = default_storage


public_media_storage = PublicMediaStorage()


def _reset_public_media_storage(*, setting, **kwargs):
    if setting == "STORAGES":
        public_media_storage._wrapped = empty


setting_changed.connect(_reset_public_media_storage)


def almacenamiento_medios_publicos():
    return public_media_storage


def normalize_account_email(email):
    return (email or "").strip().lower()


class Usuario(AbstractUser):
    email = models.EmailField("email address", unique=True, blank=True, null=True)
    historial_pausado = models.BooleanField("historial pausado", default=False)

    @property
    def nombre_visible(self):
        alias = (self.first_name or "").strip()
        if alias:
            return alias
        if self.email:
            local = self.email.partition("@")[0].strip()
            if local:
                return local
        return self.username

    def clean(self):
        super().clean()
        self.email = normalize_account_email(self.email) or None

    def save(self, *args, **kwargs):
        self.email = normalize_account_email(self.email) or None
        return super().save(*args, **kwargs)


class RegistroPendiente(models.Model):
    token_hash = models.CharField(max_length=64, primary_key=True, editable=False)
    email = models.EmailField()
    next_url = models.CharField(max_length=300, blank=True, default="")
    expires_at = models.DateTimeField(db_index=True)


def unique_catalog_slug(model_cls, name, *, exclude_pk=None, taken=None, fallback="item", max_length=120, using=None):
    base = slugify((name or "").replace("_", "-"))[:max_length].strip("-") or fallback
    queryset = model_cls.objects.using(using) if using else model_cls.objects
    if exclude_pk is not None:
        queryset = queryset.exclude(pk=exclude_pk)
    existing = set(queryset.filter(slug__startswith=base[: max_length - 10]).values_list("slug", flat=True))
    if taken:
        existing |= taken
    candidate = base
    suffix = 2
    while candidate in existing:
        tail = f"-{suffix}"
        candidate = f"{base[: max_length - len(tail)].rstrip('-') or fallback}{tail}"
        suffix += 1
    return candidate


class SlugCatalogQuerySet(models.QuerySet):
    def bulk_create(self, objs, *args, **kwargs):
        items = list(objs)
        missing = [item for item in items if not item.slug]
        if missing:
            taken = {item.slug for item in items if item.slug}
            existing = set(self.model.objects.using(self.db).values_list("slug", flat=True))
            taken |= existing
            fallback = getattr(self.model, "SLUG_FALLBACK", "item")
            max_length = self.model._meta.get_field("slug").max_length
            for item in missing:
                base = slugify((item.nombre or "").replace("_", "-"))[:max_length].strip("-") or fallback
                candidate = base
                suffix = 2
                while candidate in taken:
                    tail = f"-{suffix}"
                    candidate = f"{base[: max_length - len(tail)].rstrip('-') or fallback}{tail}"
                    suffix += 1
                item.slug = candidate
                taken.add(candidate)
        return super().bulk_create(items, *args, **kwargs)


class ElementoCatalogo(models.Model):
    nombre = models.CharField(max_length=100, unique=True)

    class Meta:
        abstract = True
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre

    @property
    def nombre_local(self):
        """Nombre en el idioma activo (los catálogos sin traducción usan el único nombre)."""
        return self.nombre


def _es_espanol(language):
    return str(language or "").startswith("es")


class Categoria(ElementoCatalogo):
    SLUG_FALLBACK = "category"

    slug = models.SlugField(max_length=120, unique=True, blank=True)
    nombre_es = models.CharField("nombre (ES)", max_length=100, blank=True, default="")
    descripcion = models.TextField("descripción", max_length=1000, blank=True, default="")
    descripcion_es = models.TextField("descripción (ES)", max_length=1000, blank=True, default="")
    alias_marcadores = models.CharField(
        "marcadores asociados", max_length=500, blank=True, default="",
        help_text="Títulos de marcadores separados por comas cuyos fotogramas ilustran esta categoría.",
    )

    objects = SlugCatalogQuerySet.as_manager()

    class Meta(ElementoCatalogo.Meta):
        verbose_name = "categoría"
        verbose_name_plural = "categorías"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_catalog_slug(
                Categoria, self.nombre, exclude_pk=self.pk, fallback=self.SLUG_FALLBACK, using=kwargs.get("using"),
            )
        return super().save(*args, **kwargs)

    def nombre_en(self, language):
        return self.nombre_es if self.nombre_es and _es_espanol(language) else self.nombre

    def descripcion_en(self, language):
        return self.descripcion_es if self.descripcion_es and _es_espanol(language) else self.descripcion

    @property
    def nombre_local(self):
        return self.nombre_en(get_language())

    @property
    def descripcion_local(self):
        return self.descripcion_en(get_language())

    def get_absolute_url(self):
        return reverse("category_detail", kwargs={"slug": self.slug or slugify(self.nombre.replace("_", "-")) or self.SLUG_FALLBACK})


class RedireccionCategoria(models.Model):
    """Slug retirado de una categoría unida o renombrada: su URL responde 301 a ``destino``."""

    slug = models.SlugField(max_length=120, unique=True)
    nombre = models.CharField("nombre anterior", max_length=100, blank=True, default="")
    destino = models.ForeignKey(Categoria, on_delete=models.CASCADE, related_name="redirecciones")
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "redirección de categoría"
        verbose_name_plural = "redirecciones de categoría"
        ordering = ("slug",)

    def __str__(self):
        return f"{self.slug} → {self.destino.slug}"


class EstadoRevision(models.TextChoices):
    PENDIENTE = "pendiente", "Pendiente"
    APROBADO = "aprobado", "Aprobado"
    RECHAZADO = "rechazado", "Rechazado"
    RETIRADO = "retirado", "Retirado"


class Actor(ElementoCatalogo):
    class Genero(models.TextChoices):
        MUJER = "mujer", "Mujer"
        HOMBRE = "hombre", "Hombre"
        TRANS = "trans", "Trans"

    biografia = models.TextField(blank=True)
    biografia_es = models.TextField("biografía (ES)", blank=True, default="")
    genero = models.CharField(
        "género", max_length=8, choices=Genero, blank=True, default="", db_index=True,
        help_text="Define la pestaña del directorio de actores. Sin dato, el perfil solo aparece en «Todos».",
    )
    inicio_carrera = models.PositiveSmallIntegerField(null=True, blank=True)
    fin_carrera = models.PositiveSmallIntegerField(null=True, blank=True)
    estado = models.CharField(max_length=12, choices=EstadoRevision, default=EstadoRevision.PENDIENTE, db_index=True)
    creado_en = models.DateTimeField(auto_now_add=True, null=True)
    actualizado_en = models.DateTimeField(auto_now=True, null=True)

    class Meta(ElementoCatalogo.Meta):
        verbose_name_plural = "actores"

    def biografia_en(self, language):
        return self.biografia_es if self.biografia_es and _es_espanol(language) else self.biografia

    @property
    def biografia_local(self):
        return self.biografia_en(get_language())

    def get_absolute_url(self):
        return reverse("actor_detail", kwargs={"slug": slugify(self.nombre) or "actor", "id": self.pk})


class Idioma(ElementoCatalogo):
    pass


class Postura(ElementoCatalogo):
    SLUG_FALLBACK = "position"

    slug = models.SlugField(max_length=120, unique=True, blank=True)

    objects = SlugCatalogQuerySet.as_manager()

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_catalog_slug(
                Postura, self.nombre, exclude_pk=self.pk, fallback=self.SLUG_FALLBACK, using=kwargs.get("using"),
            )
        return super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("position_detail", kwargs={"slug": self.slug or slugify(self.nombre.replace("_", "-")) or self.SLUG_FALLBACK})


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
    descripcion = models.CharField(max_length=1000, null=False)
    # Versión en español que se muestra en /es/. Vacía: se usa la inglesa. El slug de la URL sale
    # siempre de `nombre`, así las dos versiones comparten URL y el hreflang no apunta a redirecciones.
    nombre_es = models.CharField("título (ES)", max_length=100, blank=True, default="")
    descripcion_es = models.CharField("descripción (ES)", max_length=1000, blank=True, default="")
    # Título y descripción con los que llegó el video, guardados al reescribirlos por la API.
    textos_originales = models.JSONField(default=dict, blank=True, editable=False)
    es_premium = models.BooleanField(default=True, verbose_name="contenido premium")
    miniatura = models.FileField(upload_to=miniatura_upload_to, storage=almacenamiento_medios_publicos)
    video = models.FileField(upload_to='upload/videos')
    duracion_segundos = models.PositiveIntegerField(null=True, blank=True, editable=False)
    duracion_original_segundos = models.PositiveIntegerField(
        "duración original (segundos)", null=True, blank=True, validators=[MinValueValidator(1)],
        help_text="Duración declarada para el lanzamiento original.",
    )
    preview = models.FileField(
        upload_to="upload/previews",
        storage=almacenamiento_medios_publicos,
        blank=True,
        editable=False,
        verbose_name="vista previa",
    )
    # Cortes [inicio, segundos] del MP4 donde el origen perdió contenido y el video salta al tramo
    # siguiente. La vista previa los evita; los registran la carga por API y `reparar_huecos_videos`.
    saltos = models.JSONField(default=list, blank=True, editable=False)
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

    def titulo_en(self, language):
        return self.nombre_es if self.nombre_es and str(language or "").startswith("es") else self.nombre

    def descripcion_en(self, language):
        return self.descripcion_es if self.descripcion_es and str(language or "").startswith("es") else self.descripcion

    @property
    def titulo(self):
        """Título en el idioma activo."""
        return self.titulo_en(get_language())

    @property
    def texto(self):
        """Descripción en el idioma activo."""
        return self.descripcion_en(get_language())

    def get_absolute_url(self):
        slug = slugify(self.nombre.replace("_", "-")) or "video"
        return reverse("video_detail", kwargs={"slug": slug, "id": self.pk})


class ReproduccionesDiarias(models.Model):
    video = models.ForeignKey(Videos, on_delete=models.CASCADE)
    dia = models.DateField(db_index=True)
    total = models.PositiveBigIntegerField(default=0)
    aperturas = models.PositiveBigIntegerField("clics", default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("video", "dia"), name="reproducciones_video_dia_unico"),
        ]


class IntentoReproduccion(models.Model):
    id = models.UUIDField(primary_key=True, editable=False)
    vence = models.DateTimeField(db_index=True)


# Keep the app label and migrations consistent with the existing Studio models.
from .metadata_models import (  # noqa: E402,F401
    AliasActor, DerechosVideo, Estudio, HuellaVideo, MarcadorVideo, PortadaCategoria, RecursoMetadato,
    ReferenciaMetadatos,
)
from .seo_models import SEOChangeLog, SEOOverride, SEOSettings, SEOTemplate  # noqa: E402,F401
from .ingest_models import CargaIngesta, CredencialIngesta  # noqa: E402,F401
from .search_models import IndiceBusqueda  # noqa: E402,F401
from .member_models import (  # noqa: E402,F401
    FavoritoVideo, HistorialVideo, ReaccionVideo, SeguimientoActor, SeguimientoEstudio,
)
