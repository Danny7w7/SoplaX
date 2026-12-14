from hashlib import sha256

from django.conf import settings
from django.db import models


def huella_token_ingesta(token):
    return sha256(token.encode("ascii")).hexdigest()


class CredencialIngesta(models.Model):
    nombre = models.CharField(max_length=100)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    huella = models.CharField(max_length=64, unique=True, editable=False)
    activa = models.BooleanField(default=True)
    creada_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "credencial de API"
        verbose_name_plural = "credenciales de API"

    def __str__(self):
        return self.nombre


class CargaIngesta(models.Model):
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    clave = models.UUIDField()
    operacion = models.CharField(max_length=80)
    objeto_id = models.PositiveBigIntegerField(null=True)
    creada_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("usuario", "clave"), name="ingesta_clave_por_usuario"),
        ]
