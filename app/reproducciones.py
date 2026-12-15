"""Medición del reproductor y consultas de los totales de reproducción."""

from datetime import date, datetime, time, timedelta
from uuid import UUID, uuid4, uuid5

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import (
    BigIntegerField, BooleanField, Case, CharField, ExpressionWrapper, F, IntegerField, OuterRef, Q, Subquery, Sum,
    Value, When, Window,
)
from django.db.models.functions import Coalesce, FirstValue, Least, Mod, RowNumber, TruncDate
from django.db.models.lookups import Exact, LessThan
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
FRESH_BATCH_MAX = 8
JUST_ADDED_DAYS = 1


def token_reproduccion(video_id):
    return signing.dumps([video_id, uuid4().hex], salt=TOKEN_SALT)


def semilla_visitas(video_id):
    return (int(video_id) * VIEWS_SEED_MULT + VIEWS_SEED_ADD) % VIEWS_SEED_MOD


VIEWS_PER_REAL_MIN = 1_200
VIEWS_PER_REAL_SPREAD = 400
VIEWS_FLOOR = 1_000
VIEWS_START_SPREAD = 300
VIEWS_RAMP_DAYS = 7


def _dias_impulso(hoy=None):
    return max(0, ((hoy or timezone.localdate()) - VIEWS_BOOST_EPOCH).days)


def _dias_publicado(publicado, hoy=None):
    """Días locales desde la publicación; None si no hay fecha (se trata como antiguo)."""
    if publicado is None:
        return None
    return max(0, ((hoy or timezone.localdate()) - timezone.localdate(publicado)).days)


def visitas_estimadas(video_id, interes=0, *, publicado=None, hoy=None):
    """Conteo público variable y consistente por video que amplifica el interés real.

    El relleno nunca baja de 1.000; un video recién publicado arranca en 1.000–1.300 y
    llega a su cifra de relleno en una semana. `interes` son las aperturas y reproducciones
    reales: cada una se muestra como 1.200–1.600 vistas, así los videos que de verdad se
    ven destacan sobre el relleno.
    """
    seed = semilla_visitas(video_id)
    if seed >= 950_000:
        base = 35_000 + (seed % 50_000)
    elif seed >= 800_000:
        base = 12_000 + (seed % 23_000)
    elif seed >= 450_000:
        base = 2_400 + (seed % 9_600)
    else:
        base = VIEWS_FLOOR + (seed % 2_120)
    relleno = base + _dias_impulso(hoy) * (3 + (seed % 19))
    dias = _dias_publicado(publicado, hoy)
    if dias is not None and dias < VIEWS_RAMP_DAYS:
        inicio = min(relleno, VIEWS_FLOOR + (seed % VIEWS_START_SPREAD))
        relleno = inicio + (relleno - inicio) * dias // VIEWS_RAMP_DAYS
    por_real = VIEWS_PER_REAL_MIN + (seed % VIEWS_PER_REAL_SPREAD)
    return relleno + max(0, int(interes or 0)) * por_real


def visitas_publicas_video(video):
    reales = getattr(video, "reproducciones", 0) or 0
    if not settings.DISPLAY_VIEWS_BOOST_ENABLED or getattr(video, "pk", None) is None:
        return int(reales)
    return visitas_estimadas(
        video.pk,
        reales + (getattr(video, "visitas", 0) or 0),
        publicado=getattr(video, "fecha_publicacion", None),
    )


def _visitas_publicas_sql():
    """Misma cifra de `visitas_estimadas` calculada en la base de datos para ordenar."""
    big = BigIntegerField()
    seed = Mod(
        ExpressionWrapper(F("pk") * Value(VIEWS_SEED_MULT) + Value(VIEWS_SEED_ADD), output_field=big),
        Value(VIEWS_SEED_MOD),
        output_field=big,
    )

    def wrap(expression):
        return ExpressionWrapper(expression, output_field=big)

    def tier(start, spread):
        return wrap(Value(start) + Mod(F("_seed"), Value(spread), output_field=big))

    base = Case(
        When(_seed__gte=950_000, then=tier(35_000, 50_000)),
        When(_seed__gte=800_000, then=tier(12_000, 23_000)),
        When(_seed__gte=450_000, then=tier(2_400, 9_600)),
        default=tier(VIEWS_FLOOR, 2_120),
        output_field=big,
    )
    relleno = wrap(base + Value(_dias_impulso()) * (Value(3) + Mod(F("_seed"), Value(19), output_field=big)))
    inicio = Least(relleno, tier(VIEWS_FLOOR, VIEWS_START_SPREAD), output_field=big)
    falta = wrap(relleno - inicio)

    # Inicio de cada día local hacia atrás: el primer corte que cumple da los días publicado.
    hoy = timezone.localdate()
    rampa = [
        When(
            fecha_publicacion__gte=timezone.make_aware(datetime.combine(hoy - timedelta(days=dias), time.min)),
            then=wrap(inicio + falta * Value(dias) / Value(VIEWS_RAMP_DAYS)),
        )
        for dias in range(VIEWS_RAMP_DAYS)
    ]
    mostrado = Case(*rampa, default=relleno, output_field=big)
    por_real = tier(VIEWS_PER_REAL_MIN, VIEWS_PER_REAL_SPREAD)
    interes = wrap(F("reproducciones") + F("visitas"))
    return seed, wrap(mostrado + interes * por_real)


def con_reproducciones(videos):
    total = (
        ReproduccionesDiarias.objects.filter(video_id=OuterRef("pk"))
        .order_by().values("video_id").annotate(total=Sum("total")).values("total")
    )
    return videos.annotate(reproducciones=Coalesce(Subquery(total), Value(0), output_field=BigIntegerField()))


def _con_orden_popularidad(videos):
    """Anota los videos y devuelve el orden de «más vistos» coherente con la cifra pública."""
    if settings.DISPLAY_VIEWS_BOOST_ENABLED:
        seed, publicas = _visitas_publicas_sql()
        videos = videos.annotate(_seed=seed).annotate(_visitas_publicas=publicas)
        return videos, [F("_visitas_publicas").desc(), F("pk").desc()]
    interes = ExpressionWrapper(F("reproducciones") + F("visitas"), output_field=BigIntegerField())
    return videos, [interes.desc(), F("pk").desc()]


def ordenar_por_popularidad(videos):
    videos, orden = _con_orden_popularidad(videos)
    return videos.order_by(*orden)


def _inicio_ventana_recien_subido(hoy=None):
    """Medianoche local desde la cual el lote reciente se anuncia como «Premiere» / «Estreno»."""
    fecha = (hoy or timezone.localdate()) - timedelta(days=JUST_ADDED_DAYS)
    return timezone.make_aware(datetime.combine(fecha, time.min))


def _anotar_lote_reciente(videos, *, recency_order, excluir=None, hoy=None):
    """Anota `fresh_badge` sobre el lote del último día con subidas (mínimo 4, máximo 8).

    Si hoy no hubo subidas, el lote cae al último día con videos publicados (ayer o
    incluso hace una semana), así la etiqueta siempre aparece. Cuando el video se
    publicó hoy o ayer muestra «Premiere» («Estreno»); si es anterior o no tiene fecha, pasa a
    «New» («Nuevo») para mantener la credibilidad sin perder el gancho de novedad.
    """
    upload_day = TruncDate("fecha_publicacion")
    latest_day = Window(expression=FirstValue(upload_day), order_by=recency_order)
    fresh_cond = Q(new_pos__lte=FEATURED_NEW_SLOTS) | (
        Q(new_pos__lte=FRESH_BATCH_MAX) & Exact(F("_upload_day"), F("_latest_day"))
    )
    fresh_label = Case(
        When(fecha_publicacion__gte=_inicio_ventana_recien_subido(hoy), then=Value("just_added")),
        default=Value("new"),
        output_field=CharField(),
    )
    branches = []
    if excluir is not None:
        branches.append(When(excluir, then=Value("")))
    branches.append(When(fresh_cond, then=fresh_label))
    return (
        videos
        .alias(_upload_day=upload_day, _latest_day=latest_day)
        .annotate(fresh_badge=Case(*branches, default=Value(""), output_field=CharField()))
    )


def ordenar_mas_recientes(videos):
    return videos.order_by("-pk")


def ordenar_recientes_destacados(videos):
    """Ordena de más nuevo a más antiguo y etiqueta el último lote publicado."""
    recency_order = [F("pk").desc()]
    videos = videos.alias(new_pos=Window(expression=RowNumber(), order_by=recency_order))
    return _anotar_lote_reciente(videos, recency_order=recency_order).order_by("-pk")


def ordenar_catalogo_inicio(videos):
    """Coloca los videos recién subidos arriba y mezcla uno que otro más visto."""
    recency_order = [F("pk").desc()]
    videos, popularity_order = _con_orden_popularidad(videos)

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
    # Marks the videos that popularity, not recency, brought to their spot.
    popular_cond = Q(new_pos__gt=FEATURED_NEW_SLOTS) & LessThan(F("pop_pos") * Value(5), F("new_pos") * Value(2))
    popular_pick = Case(
        When(popular_cond, then=Value(True)),
        default=Value(False),
        output_field=BooleanField(),
    )
    videos = (
        videos
        .annotate(new_pos=new_pos, pop_pos=pop_pos)
        .annotate(mix_tier=mix_tier, mix_score=mix_score, popular_pick=popular_pick)
    )
    return _anotar_lote_reciente(videos, recency_order=recency_order, excluir=popular_cond).order_by(
        "mix_tier", "mix_score", "new_pos", "-pk",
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
