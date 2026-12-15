from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class FavoritoVideo(models.Model):
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="videos_guardados",
    )
    video = models.ForeignKey(
        "Videos",
        on_delete=models.CASCADE,
        related_name="guardados",
    )
    creado_en = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "video guardado"
        verbose_name_plural = "videos guardados"
        ordering = ("-creado_en", "-pk")
        constraints = [
            models.UniqueConstraint(fields=("usuario", "video"), name="favorito_usuario_video_unico"),
        ]
        indexes = [
            models.Index(fields=("usuario", "-creado_en"), name="favorito_usuario_reciente_idx"),
        ]

    def __str__(self):
        return f"{self.usuario_id} · video {self.video_id}"


class ReaccionVideo(models.Model):
    class Valor(models.IntegerChoices):
        ME_GUSTA = 1, "Me gusta"
        NO_ME_GUSTA = -1, "No me gusta"

    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="reacciones_video",
    )
    video = models.ForeignKey(
        "Videos",
        on_delete=models.CASCADE,
        related_name="reacciones",
    )
    valor = models.SmallIntegerField(choices=Valor)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "reacción de video"
        verbose_name_plural = "reacciones de video"
        ordering = ("-actualizado_en", "-pk")
        constraints = [
            models.UniqueConstraint(fields=("usuario", "video"), name="reaccion_usuario_video_unico"),
            models.CheckConstraint(condition=Q(valor__in=(-1, 1)), name="reaccion_valor_valido"),
        ]
        indexes = [
            models.Index(fields=("video", "valor"), name="reaccion_video_valor_idx"),
            models.Index(fields=("usuario", "valor", "-actualizado_en"), name="reaccion_usuario_reciente_idx"),
        ]

    def __str__(self):
        return f"{self.usuario_id} · video {self.video_id} ({self.valor})"


class HistorialVideo(models.Model):
    RESUME_MIN_SECONDS = 10
    RESUME_TAIL_SECONDS = 15
    COMPLETE_RATIO = 0.9

    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="historial_videos",
    )
    video = models.ForeignKey(
        "Videos",
        on_delete=models.CASCADE,
        related_name="entradas_historial",
    )
    posicion_segundos = models.PositiveIntegerField(default=0)
    duracion_segundos = models.PositiveIntegerField(null=True, blank=True)
    completado = models.BooleanField(default=False, db_index=True)
    visto_en = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        verbose_name = "historial de video"
        verbose_name_plural = "historial de videos"
        ordering = ("-visto_en", "-pk")
        constraints = [
            models.UniqueConstraint(fields=("usuario", "video"), name="historial_usuario_video_unico"),
        ]
        indexes = [
            models.Index(fields=("usuario", "-visto_en"), name="historial_usuario_reciente_idx"),
            models.Index(fields=("usuario", "completado", "-visto_en"), name="historial_continuar_idx"),
        ]

    def __str__(self):
        return f"{self.usuario_id} · video {self.video_id} ({self.posicion_segundos}s)"

    @classmethod
    def es_posicion_completada(cls, posicion, duracion):
        if not duracion or duracion <= 0:
            return False
        if posicion >= duracion * cls.COMPLETE_RATIO:
            return True
        return duracion >= 60 and (duracion - posicion) <= cls.RESUME_TAIL_SECONDS

    @property
    def duracion_efectiva(self):
        return self.duracion_segundos or getattr(self.video, "duracion_segundos", None)

    @property
    def progreso_porcentaje(self):
        if self.completado:
            return 100
        total = self.duracion_efectiva
        if not total or total <= 0:
            return 0
        return min(100, max(0, round((self.posicion_segundos / total) * 100)))

    @property
    def es_reanudable(self):
        if self.completado or self.posicion_segundos < self.RESUME_MIN_SECONDS:
            return False
        total = self.duracion_efectiva
        if total and total > self.RESUME_MIN_SECONDS + self.RESUME_TAIL_SECONDS:
            return self.posicion_segundos < total - self.RESUME_TAIL_SECONDS
        return True


class SeguimientoActor(models.Model):
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="actores_seguidos",
    )
    actor = models.ForeignKey(
        "Actor",
        on_delete=models.CASCADE,
        related_name="seguidores",
    )
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "seguimiento de actor"
        verbose_name_plural = "seguimientos de actores"
        ordering = ("-creado_en", "-pk")
        constraints = [
            models.UniqueConstraint(fields=("usuario", "actor"), name="seguimiento_usuario_actor_unico"),
        ]
        indexes = [
            models.Index(fields=("usuario", "-creado_en"), name="seg_actor_usuario_idx"),
        ]

    def __str__(self):
        return f"{self.usuario_id} · actor {self.actor_id}"


class SeguimientoEstudio(models.Model):
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="estudios_seguidos",
    )
    estudio = models.ForeignKey(
        "Estudio",
        on_delete=models.CASCADE,
        related_name="seguidores",
    )
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "seguimiento de estudio"
        verbose_name_plural = "seguimientos de estudios"
        ordering = ("-creado_en", "-pk")
        constraints = [
            models.UniqueConstraint(fields=("usuario", "estudio"), name="seguimiento_usuario_estudio_unico"),
        ]
        indexes = [
            models.Index(fields=("usuario", "-creado_en"), name="seg_estudio_usuario_idx"),
        ]

    def __str__(self):
        return f"{self.usuario_id} · estudio {self.estudio_id}"
