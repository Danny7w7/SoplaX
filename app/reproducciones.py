"""Medición del reproductor y consultas de los totales de reproducción."""

from datetime import timedelta
from uuid import UUID, uuid4

from django.core import signing
from django.db import transaction
from django.db.models import BigIntegerField, F, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST
from django_ratelimit.core import is_ratelimited
from redis.exceptions import RedisError

from .models import IntentoReproduccion, ReproduccionesDiarias, Videos


TOKEN_SALT = "soplax.reproduccion.v1"
TOKEN_AGE = 24 * 60 * 60


def token_reproduccion(video_id):
    return signing.dumps([video_id, uuid4().hex], salt=TOKEN_SALT)


def con_reproducciones(videos):
    total = (
        ReproduccionesDiarias.objects.filter(video_id=OuterRef("pk"))
        .order_by().values("video_id").annotate(total=Sum("total")).values("total")
    )
    return videos.annotate(reproducciones=Coalesce(Subquery(total), Value(0), output_field=BigIntegerField()))


def registrar_intento(video_id, intento_id, vence, dia):
    with transaction.atomic():
        _, nuevo = IntentoReproduccion.objects.get_or_create(pk=intento_id, defaults={"vence": vence})
        if nuevo:
            contador, _ = ReproduccionesDiarias.objects.get_or_create(video_id=video_id, dia=dia)
            ReproduccionesDiarias.objects.filter(pk=contador.pk).update(total=F("total") + 1)


@require_POST
@never_cache
@csrf_protect
def registrar_reproduccion(request, id):
    token = request.POST.get("intento", "")
    if not token or len(token) > 256:
        return HttpResponse(status=400)
    try:
        video_id, intento = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_AGE)
    except signing.SignatureExpired:
        return HttpResponse(status=410)
    except signing.BadSignature:
        return HttpResponse(status=400)
    if video_id != id:
        return HttpResponse(status=400)
    try:
        if is_ratelimited(request, group="reproducciones", key="ip", rate="120/m", increment=True):
            return HttpResponse(status=429)
    except RedisError:
        return HttpResponse(status=503)
    if not Videos.objects.publicos().filter(pk=id).exclude(video="").exists():
        return HttpResponse(status=404)
    ahora = timezone.now()
    # Retain receipts at least as long as the signed token could still be retried.
    registrar_intento(id, UUID(hex=intento), ahora + timedelta(seconds=TOKEN_AGE), ahora.date())
    return HttpResponse(status=204)
