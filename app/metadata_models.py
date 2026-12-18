from pathlib import Path
from unicodedata import normalize
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage, default_storage
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import get_language

from .models import EstadoRevision, almacenamiento_medios_publicos


def nombre_normalizado(name):
    return "".join(c for c in normalize("NFKD", name.casefold()) if c.isalnum())


def ruta_recurso(_instance, filename):
    return f"upload/metadatos/{uuid4().hex}{Path(filename).suffix.lower()}"


def almacenamiento_derechos():
    if settings.DEVELOPMENT:
        return FileSystemStorage(location=Path(settings.MEDIA_ROOT).parent / ".local" / "derechos-privados")
    return default_storage


def ruta_evidencia(_instance, _filename):
    return f"derechos-privados/{uuid4().hex}.pdf"


class Estudio(models.Model):
    nombre = models.CharField(max_length=150)
    nombre_corto = models.CharField(max_length=100, blank=True)
    descripcion = models.TextField(blank=True)
    descripcion_es = models.TextField("descripción (ES)", blank=True, default="")
    url = models.URLField(max_length=1000, blank=True)
    red = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="sitios")
    superior = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="filiales")
    estado = models.CharField(max_length=12, choices=EstadoRevision, default=EstadoRevision.PENDIENTE)

    class Meta:
        ordering = ("nombre", "pk")

    def __str__(self):
        return self.nombre

    @property
    def nombre_local(self):
        return self.nombre

    def descripcion_en(self, language):
        return self.descripcion_es if self.descripcion_es and str(language or "").startswith("es") else self.descripcion

    @property
    def descripcion_local(self):
        return self.descripcion_en(get_language())

    def get_absolute_url(self):
        return reverse("studio_detail", kwargs={"slug": slugify(self.nombre.replace("_", "-")) or "studio", "id": self.pk})

    def clean(self):
        ancestors = [self.red, self.superior]
        seen = set()
        while ancestors:
            item = ancestors.pop()
            if item is None or item.pk in seen:
                continue
            if item.pk == self.pk:
                raise ValidationError("La red y la productora superior deben formar una jerarquía sin ciclos.")
            seen.add(item.pk)
            ancestors.extend((item.red, item.superior))


class ReferenciaMetadatos(models.Model):
    class Tipo(models.TextChoices):
        VIDEO = "video", "Video"
        ACTOR = "actor", "Actor"
        ESTUDIO = "estudio", "Estudio"
        ETIQUETA = "etiqueta", "Etiqueta"

    proveedor = models.SlugField(max_length=40)
    tipo = models.CharField(max_length=10, choices=Tipo)
    identificador = models.CharField(max_length=160)
    nombre = models.CharField(max_length=255, blank=True)
    video = models.ForeignKey("Videos", on_delete=models.CASCADE, null=True, blank=True, related_name="referencias_metadatos")
    actor = models.ForeignKey("Actor", on_delete=models.CASCADE, null=True, blank=True, related_name="referencias_metadatos")
    estudio = models.ForeignKey(Estudio, on_delete=models.CASCADE, null=True, blank=True, related_name="referencias_metadatos")
    categoria = models.ForeignKey("Categoria", on_delete=models.SET_NULL, null=True, blank=True)
    postura = models.ForeignKey("Postura", on_delete=models.SET_NULL, null=True, blank=True)
    estado = models.CharField(max_length=12, choices=EstadoRevision, default=EstadoRevision.PENDIENTE, db_index=True)
    datos = models.JSONField(default=dict, blank=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "referencia de metadatos"
        verbose_name_plural = "referencias de metadatos"
        constraints = [
            models.UniqueConstraint(fields=["proveedor", "tipo", "identificador"], name="metadatos_fuente_id_unico"),
            models.CheckConstraint(
                condition=(
                    Q(tipo="video", video__isnull=False, actor__isnull=True, estudio__isnull=True)
                    | Q(tipo="actor", video__isnull=True, actor__isnull=False, estudio__isnull=True)
                    | Q(tipo="estudio", video__isnull=True, actor__isnull=True, estudio__isnull=False)
                ) & Q(categoria__isnull=True, postura__isnull=True)
                | Q(tipo="etiqueta", video__isnull=True, actor__isnull=True, estudio__isnull=True)
                & (Q(categoria__isnull=True) | Q(postura__isnull=True)),
                name="metadatos_tipo_y_destino_validos",
            ),
        ]

    def __str__(self):
        return self.nombre or f"{self.proveedor} · {self.identificador}"

    def clean(self):
        if self.tipo == self.Tipo.ETIQUETA and self.estado == EstadoRevision.APROBADO:
            if (self.categoria_id is None) == (self.postura_id is None):
                raise ValidationError("Para aprobar, selecciona una categoría o una postura local.")


class AliasActor(models.Model):
    actor = models.ForeignKey("Actor", on_delete=models.CASCADE, related_name="alias_profesionales")
    nombre = models.CharField(max_length=100)
    normalizado = models.CharField(max_length=255, editable=False, db_index=True)
    proveedor = models.SlugField(max_length=40, blank=True)
    identificador = models.CharField(max_length=160, blank=True)
    estudio = models.ForeignKey(Estudio, on_delete=models.SET_NULL, null=True, blank=True)
    estado = models.CharField(max_length=12, choices=EstadoRevision, default=EstadoRevision.PENDIENTE)

    class Meta:
        verbose_name = "alias profesional"
        verbose_name_plural = "alias profesionales"
        constraints = [
            models.UniqueConstraint(fields=["actor", "normalizado"], name="alias_actor_normalizado_unico"),
        ]

    def __str__(self):
        return self.nombre

    def clean(self):
        self.normalizado = nombre_normalizado(self.nombre)
        if not self.normalizado:
            raise ValidationError({"nombre": "Escribe un alias con letras o números."})
        if self.actor_id and AliasActor.objects.filter(
            actor_id=self.actor_id, normalizado=self.normalizado,
        ).exclude(pk=self.pk).exists():
            raise ValidationError({"nombre": "El perfil ya tiene este alias."})

    def save(self, *args, **kwargs):
        self.normalizado = nombre_normalizado(self.nombre)
        return super().save(*args, **kwargs)


class MarcadorVideo(models.Model):
    video = models.ForeignKey("Videos", on_delete=models.CASCADE, related_name="marcadores")
    referencia = models.ForeignKey(ReferenciaMetadatos, on_delete=models.SET_NULL, null=True, blank=True)
    identificador = models.CharField(max_length=160, blank=True)
    titulo = models.CharField(max_length=200)
    inicio = models.PositiveIntegerField(help_text="Segundos desde el inicio.")
    fin = models.PositiveIntegerField(null=True, blank=True, help_text="Segundos desde el inicio.")
    estado = models.CharField(max_length=12, choices=EstadoRevision, default=EstadoRevision.PENDIENTE, db_index=True)
    archivo_validado = models.CharField(max_length=100, blank=True, editable=False)

    class Meta:
        verbose_name = "marcador"
        verbose_name_plural = "marcadores"
        ordering = ("inicio", "pk")
        constraints = [
            models.UniqueConstraint(fields=["referencia", "identificador"], name="marcador_fuente_id_unico"),
            models.CheckConstraint(condition=Q(fin__isnull=True) | Q(fin__gte=F("inicio")), name="marcador_intervalo_valido"),
        ]

    def __str__(self):
        return self.titulo

    def clean(self):
        if self.referencia_id and self.referencia.video_id != self.video_id:
            raise ValidationError({"referencia": "La referencia debe pertenecer a este video."})
        if self.fin is not None and self.inicio is not None and self.fin < self.inicio:
            raise ValidationError({"fin": "El final debe ser igual o posterior al inicio."})
        if self.estado == EstadoRevision.APROBADO and self.video_id and self.inicio is not None:
            duration = self.video.duracion_segundos
            if not self.video.video or duration is None or self.inicio >= duration or (self.fin or 0) > duration:
                raise ValidationError({"estado": "La aprobación requiere un archivo medido y un intervalo dentro de su duración."})
            self.archivo_validado = self.video.video.name


def ruta_portada_categoria(instance, _filename):
    return f"upload/portadas-categorias/{instance.video_id}-{instance.segundo}-{uuid4().hex[:12]}.webp"


class PortadaCategoria(models.Model):
    """Fotograma de un video que ilustra categorías en el directorio público."""

    class Origen(models.TextChoices):
        MARCADOR = "marcador", "Marcador"
        MANUAL = "manual", "Elegida en Studio"
        MINIATURA = "miniatura", "Miniatura del video"

    origen = models.CharField(max_length=10, choices=Origen)
    video = models.ForeignKey("Videos", on_delete=models.CASCADE, related_name="portadas_categoria")
    marcador = models.ForeignKey(
        MarcadorVideo, on_delete=models.CASCADE, null=True, blank=True, related_name="portadas",
    )
    categoria = models.ForeignKey(
        "Categoria", on_delete=models.CASCADE, null=True, blank=True, related_name="portadas_manuales",
    )
    segundo = models.PositiveIntegerField(help_text="Segundo del video del que se extrae el fotograma.")
    archivo_video = models.CharField(max_length=100, blank=True, editable=False)
    imagen = models.FileField(
        upload_to=ruta_portada_categoria, storage=almacenamiento_medios_publicos, blank=True, max_length=150,
    )
    descartada = models.BooleanField(default=False, db_index=True)
    verificada = models.BooleanField(
        default=False, db_index=True, help_text="Revisada y aprobada en Studio.",
    )
    creada = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "portada de categoría"
        verbose_name_plural = "portadas de categorías"
        ordering = ("pk",)
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(origen="marcador", marcador__isnull=False, categoria__isnull=True)
                    | Q(origen__in=["manual", "miniatura"], marcador__isnull=True, categoria__isnull=False)
                ),
                name="portada_categoria_origen_valido_v2",
            ),
            models.UniqueConstraint(fields=["marcador", "segundo"], name="portada_marcador_segundo_unica"),
            models.UniqueConstraint(fields=["categoria", "video", "segundo", "origen"], name="portada_elegida_unica"),
        ]

    def __str__(self):
        return f"{self.get_origen_display()} · video {self.video_id} · {self.segundo} s"


class RecursoMetadato(models.Model):
    class Tipo(models.TextChoices):
        RETRATO = "retrato", "Imagen de perfil"
        GALERIA = "galeria", "Galería"
        IMAGEN = "imagen", "Imagen de escena"
        PORTADA = "portada", "Portada"
        FONDO = "fondo", "Fondo"
        TRAILER = "trailer", "Tráiler"
        LOGO = "logo", "Logotipo"

    video = models.ForeignKey("Videos", on_delete=models.CASCADE, null=True, blank=True, related_name="recursos_metadatos")
    actor = models.ForeignKey("Actor", on_delete=models.CASCADE, null=True, blank=True, related_name="recursos_metadatos")
    estudio = models.ForeignKey(Estudio, on_delete=models.CASCADE, null=True, blank=True, related_name="recursos_metadatos")
    referencia = models.ForeignKey(ReferenciaMetadatos, on_delete=models.SET_NULL, null=True, blank=True)
    tipo = models.CharField(max_length=12, choices=Tipo)
    variante = models.CharField(max_length=60, blank=True)
    url_origen = models.URLField(max_length=1000, blank=True)
    archivo = models.FileField(upload_to=ruta_recurso, blank=True)
    ancho = models.PositiveIntegerField(null=True, blank=True)
    alto = models.PositiveIntegerField(null=True, blank=True)
    orden = models.PositiveSmallIntegerField(default=0)
    estado = models.CharField(max_length=12, choices=EstadoRevision, default=EstadoRevision.PENDIENTE, db_index=True)
    autorizacion = models.CharField(max_length=240, blank=True, help_text="Referencia interna de la autorización de uso.")

    class Meta:
        verbose_name = "recurso de metadatos"
        verbose_name_plural = "recursos de metadatos"
        ordering = ("orden", "pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(video__isnull=False, actor__isnull=True, estudio__isnull=True)
                | Q(video__isnull=True, actor__isnull=False, estudio__isnull=True)
                | Q(video__isnull=True, actor__isnull=True, estudio__isnull=False),
                name="recurso_un_solo_destino_local",
            ),
        ]

    def __str__(self):
        return f"{self.get_tipo_display()} · {self.actor or self.video or self.estudio}"

    def clean(self):
        owners = (self.video_id, self.actor_id, self.estudio_id)
        if sum(value is not None for value in owners) != 1:
            raise ValidationError("Asocia el recurso con un solo video, actor o estudio.")
        if self.referencia_id and (self.referencia.video_id, self.referencia.actor_id, self.referencia.estudio_id) != owners:
            raise ValidationError({"referencia": "La referencia debe apuntar al dueño de este recurso."})
        if self.estado == EstadoRevision.APROBADO and (not self.archivo or not self.autorizacion.strip()):
            raise ValidationError({"estado": "Adjunta el archivo propio y la referencia de autorización."})


class HuellaVideo(models.Model):
    class Algoritmo(models.TextChoices):
        SHA256 = "SHA256", "SHA-256"
        OSHASH = "OSHASH", "OpenSubtitles"
        PHASH = "PHASH", "Perceptual"

    video = models.ForeignKey("Videos", on_delete=models.CASCADE, related_name="huellas")
    referencia = models.ForeignKey(ReferenciaMetadatos, on_delete=models.SET_NULL, null=True, blank=True)
    algoritmo = models.CharField(max_length=8, choices=Algoritmo)
    valor = models.CharField(max_length=64, validators=[RegexValidator(r"\A[0-9a-f]+\Z")])
    duracion_segundos = models.PositiveIntegerField(null=True, blank=True)
    datos_origen = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = "huella de video"
        verbose_name_plural = "huellas de video"
        constraints = [
            models.UniqueConstraint(fields=["video", "referencia", "algoritmo", "valor"], name="huella_video_fuente_unica"),
            models.UniqueConstraint(fields=["video", "algoritmo", "valor"], condition=Q(referencia__isnull=True), name="huella_video_local_unica"),
        ]
        indexes = [models.Index(fields=["algoritmo", "valor"], name="huella_tipo_valor_idx")]

    def clean(self):
        if self.referencia_id and self.referencia.video_id != self.video_id:
            raise ValidationError({"referencia": "La referencia debe pertenecer a este video."})
        if len(self.valor) != (64 if self.algoritmo == self.Algoritmo.SHA256 else 16):
            raise ValidationError({"valor": "Longitud de huella inválida para este algoritmo."})

    def __str__(self):
        return f"{self.get_algoritmo_display()} · video {self.video_id}"


class DerechosVideo(models.Model):
    video = models.OneToOneField("Videos", on_delete=models.CASCADE, related_name="derechos")
    estado = models.CharField(max_length=12, choices=EstadoRevision, default=EstadoRevision.PENDIENTE, db_index=True)
    distribucion = models.BooleanField(default=False, verbose_name="Distribución autorizada en SoplaX")
    mayoria_edad = models.BooleanField(default=False, verbose_name="Mayoría de edad verificada")
    consentimiento = models.BooleanField(default=False, verbose_name="Consentimiento verificado")
    vence = models.DateField(null=True, blank=True)
    restricciones = models.TextField(blank=True)
    referencia_privada = models.CharField(max_length=240, blank=True, help_text="Identificador del expediente privado.")
    evidencia = models.FileField(storage=almacenamiento_derechos, upload_to=ruta_evidencia, blank=True)
    motivo = models.TextField(blank=True, help_text="Decisión editorial, restricciones o solicitud de retirada.")

    class Meta:
        verbose_name = "revisión de derechos"
        verbose_name_plural = "revisiones de derechos"

    def __str__(self):
        return self.video.nombre

    def clean(self):
        if self.estado != EstadoRevision.APROBADO:
            return
        if not self.video_id or not self.video.video:
            raise ValidationError({"estado": "El video debe tener un archivo para publicarse."})
        if not (self.distribucion and self.mayoria_edad and self.consentimiento):
            raise ValidationError({"estado": "Confirma distribución, mayoría de edad y consentimiento."})
        if not (self.referencia_privada.strip() or self.evidencia):
            raise ValidationError({"estado": "Registra la evidencia o la referencia al expediente privado."})
        if self.vence and self.vence < timezone.localdate():
            raise ValidationError({"vence": "La autorización debe estar vigente."})
        if self.restricciones.strip():
            raise ValidationError({"restricciones": "Resuelve las restricciones de distribución antes de aprobar."})
