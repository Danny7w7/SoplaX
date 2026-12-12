"""Medición del reproductor y consultas de los totales de reproducción."""

from datetime import date, timedelta
from uuid import UUID, uuid4, uuid5

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import BigIntegerField, Case, ExpressionWrapper, F, IntegerField, OuterRef, Subquery, Sum, Value, When, Window
from django.db.models.functions import Coalesce, Least, Mod, RowNumber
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
VIEWS_BOOST_EPOCH = date(2026, 12, 1)
VIEWS_SEED_MULT = 1103515245
VIEWS_SEED_ADD = 12345
VIEWS_SEED_MOD = 1000003
FEATURED_NEW_SLOTS = 4


def token_reproduccion(video_id):
    return signing.dumps([video_id, uuid4().hex], salt=TOKEN_SALT)


def semilla_visitas(video_id):
    return (int(video_id) * VIEWS_SEED_MULT + VIEWS_SEED_ADD) % VIEWS_SEED_MOD


def visitas_estimadas(video_id, reales=0, *, hoy=None):
    """Conteo público variable y consistente por video mientras crece el tráfico real."""
    seed = semilla_visitas(video_id)
    if seed >= 950_000:
        base = 35_000 + (seed % 50_000)
    elif seed >= 800_000:
        base = 12_000 + (seed % 23_000)
    elif seed >= 450_000:
        base = 2_400 + (seed % 9_600)
    else:
        base = 280 + (seed % 2_120)
    today = hoy or timezone.localdate()
    days = max(0, (today - VIEWS_BOOST_EPOCH).days)
    drift = days * (3 + (seed % 19))
    return base + drift + max(0, int(reales or 0))


def visitas_publicas_video(video):
    reales = getattr(video, "reproducciones", 0) or 0
    if not settings.DISPLAY_VIEWS_BOOST_ENABLED or getattr(video, "pk", None) is None:
        return int(reales)
    return visitas_estimadas(video.pk, reales)


def con_reproducciones(videos):
    total = (
        ReproduccionesDiarias.objects.filter(video_id=OuterRef("pk"))
        .order_by().values("video_id").annotate(total=Sum("total")).values("total")
    )
    return videos.annotate(reproducciones=Coalesce(Subquery(total), Value(0), output_field=BigIntegerField()))


def _orden_popularidad():
    popularity_order = [
        ExpressionWrapper(F("reproducciones") + F("visitas"), output_field=BigIntegerField()).desc(),
    ]
    if settings.DISPLAY_VIEWS_BOOST_ENABLED:
        popularity_order.append(
            Mod(
                ExpressionWrapper(
                    F("pk") * Value(VIEWS_SEED_MULT) + Value(VIEWS_SEED_ADD),
                    output_field=BigIntegerField(),
                ),
                Value(VIEWS_SEED_MOD),
            ).desc()
        )
    popularity_order.append(F("pk").desc())
    return popularity_order


def ordenar_por_popularidad(videos):
    return videos.order_by(*_orden_popularidad())


def ordenar_mas_recientes(videos):
    return videos.order_by("-pk")


def ordenar_catalogo_inicio(videos):
    """Coloca los videos recién subidos arriba y mezcla uno que otro más visto."""
    recency_order = [F("pk").desc()]
    popularity_order = _orden_popularidad()

    new_pos = Window(expression=RowNumber(), order_by=recency_order)
    pop_pos = Window(expression=RowNumber(), order_by=popularity_order)
    mix_tier = Case(
        When(new_pos__lte=FEATURED_NEW_SLOTS, then=Value(0)),
        default=Value(1),
        output_field=IntegerField(),
    )
    mix_score = Case(
        When(new_pos__lte=FEATURED_NEW_SLOTS, then=F("new_pos")),
        default=Least(
            ExpressionWrapper(F("new_pos") * Value(2), output_field=BigIntegerField()),
            ExpressionWrapper(F("pop_pos") * Value(5), output_field=BigIntegerField()),
        ),
        output_field=BigIntegerField(),
    )
    return (
        videos
        .annotate(new_pos=new_pos, pop_pos=pop_pos)
        .annotate(mix_tier=mix_tier, mix_score=mix_score)
        .order_by("mix_tier", "mix_score", "new_pos", "-pk")
    )


APERTURA_NAMESPACE = UUID("6f1d3b8e-2c4a-4e7f-9a51-3c0b7d2e8f14")


def comprobante_apertura(intento_id):
    """Comprobante propio de la apertura, distinto del de la reproducción del mismo intento."""
    return uuid5(APERTURA_NAMESPACE, intento_id.hex)


def registrar_intento(video_id, intento_id, vence, dia):
    with transaction.atomic():
        _, nuevo = IntentoReproduccion.objects.get_or_create(pk=intento_id, defaults={"vence": vence})
        if nuevo:
            contador, _ = ReproduccionesDiarias.objects.get_or_create(video_id=video_id, dia=dia)
            ReproduccionesDiarias.objects.filter(pk=contador.pk).update(total=F("total") + 1)


def registrar_clic(video_id, intento_id, vence, dia):
    with transaction.atomic():
        _, nuevo = IntentoReproduccion.objects.get_or_create(
            pk=comprobante_apertura(intento_id), defaults={"vence": vence}
        )
        if nuevo:
            Videos.objects.filter(pk=video_id).update(visitas=F("visitas") + 1)
            contador, _ = ReproduccionesDiarias.objects.get_or_create(video_id=video_id, dia=dia)
            ReproduccionesDiarias.objects.filter(pk=contador.pk).update(aperturas=F("aperturas") + 1)


def _intento_valido(request, id, grupo):
    """Devuelve el UUID del intento firmado o la respuesta de error correspondiente."""
    token = request.POST.get("intento", "")
    if not token or len(token) > 256:
        return None, HttpResponse(status=400)
    try:
        video_id, intento = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_AGE)
    except signing.SignatureExpired:
        return None, HttpResponse(status=410)
    except signing.BadSignature:
        return None, HttpResponse(status=400)
    if video_id != id:
        return None, HttpResponse(status=400)
    try:
        if is_ratelimited(request, group=grupo, key="ip", rate="120/m", increment=True):
            return None, HttpResponse(status=429)
    except RedisError:
        return None, HttpResponse(status=503)
    if not Videos.objects.publicos().filter(pk=id).exclude(video="").exists():
        return None, HttpResponse(status=404)
    return UUID(hex=intento), None


@require_POST
@never_cache
@csrf_protect
def registrar_reproduccion(request, id):
    intento, error = _intento_valido(request, id, "reproducciones")
    if error:
        return error
    ahora = timezone.now()
    # Retain receipts at least as long as the signed token could still be retried.
    registrar_intento(id, intento, ahora + timedelta(seconds=TOKEN_AGE), timezone.localdate(ahora))
    return HttpResponse(status=204)


@require_POST
@never_cache
@csrf_protect
def registrar_apertura(request, id):
    intento, error = _intento_valido(request, id, "aperturas")
    if error:
        return error
    ahora = timezone.now()
    registrar_clic(id, intento, ahora + timedelta(seconds=TOKEN_AGE), timezone.localdate(ahora))
    return HttpResponse(status=204)
