"""Studio: panel de rendimiento de los videos a partir de las reproducciones válidas y los clics."""

from dataclasses import dataclass
from datetime import date, timedelta

from django.core.paginator import Paginator
from django.db.models import BigIntegerField, Count, Max, Min, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_safe

from .models import ReproduccionesDiarias, Videos
from .studio import has_model_perm, require_model_perm, studio_required


PERIODS = (7, 30, 90)
DEFAULT_PERIOD = 30
PAGE_SIZE = 25

# Clave de orden -> (etiqueta de la cabecera, campos de orden)
ORDERINGS = {
    "periodo": ("Reproducciones", ("-periodo", "-total", "-pk")),
    "variacion": ("Variación", ()),  # Se ordena en Python con _by_change.
    "hoy": ("Hoy", ("-hoy", "-periodo", "-pk")),
    "total": ("Total válidas", ("-total", "-pk")),
    "clics": ("Clics", ("-visitas", "-pk")),
    "recientes": ("Más recientes", ("-pk",)),
}

CHART_WIDTH = 720
CHART_HEIGHT = 220
CHART_PAD_LEFT = 44
CHART_PAD_RIGHT = 12
CHART_PAD_TOP = 12
CHART_PAD_BOTTOM = 28
BAR_MAX = 24
BAR_RADIUS = 4


@dataclass(frozen=True)
class Period:
    days: int
    today: date
    start: date
    previous_start: date

    @classmethod
    def from_request(cls, request):
        raw = request.GET.get("dias", "")
        days = int(raw) if raw.isdecimal() and int(raw) in PERIODS else DEFAULT_PERIOD
        # Los días de ReproduccionesDiarias se cuentan en la zona del sitio (TIME_ZONE).
        today = timezone.localdate()
        start = today - timedelta(days=days - 1)
        return cls(days, today, start, start - timedelta(days=days))

    def range_filter(self, prefix=""):
        return Q(**{f"{prefix}dia__gte": self.start, f"{prefix}dia__lte": self.today})

    def previous_filter(self, prefix=""):
        return Q(**{f"{prefix}dia__gte": self.previous_start, f"{prefix}dia__lt": self.start})


# ---------------------------------------------------------------------------
# Cálculos
# ---------------------------------------------------------------------------

def decimal_label(value):
    """Número con un decimal y coma, sin «,0» final: 22.0 → «22», 333.14 → «333,1»."""
    return f"{value:.1f}".removesuffix(".0").replace(".", ",")


def change_percent(current, previous):
    """Variación porcentual; None cuando no hay período anterior con qué comparar."""
    if not previous:
        return None
    return round((current - previous) * 100 / previous)


def change_label(current, previous):
    change = change_percent(current, previous)
    if change is None:
        return "Nuevo" if current else "—"
    if change == 0:
        return "Sin cambio"
    return f"{change:+d} %".replace("-", "−")


def change_tone(current, previous):
    change = change_percent(current, previous)
    if change is None or change == 0:
        return "neutral"
    return "up" if change > 0 else "down"


def click_rate(valid_plays, clicks):
    """Porcentaje de clics que terminan en una reproducción válida."""
    if not clicks:
        return None
    return round(valid_plays * 100 / clicks)


def _plays_subquery(condition):
    plays = (
        ReproduccionesDiarias.objects.filter(condition, video_id=OuterRef("pk"))
        .order_by().values("video_id").annotate(suma=Sum("total")).values("suma")
    )
    return Coalesce(Subquery(plays), Value(0), output_field=BigIntegerField())


def with_period_stats(videos, period):
    return videos.annotate(
        periodo=_plays_subquery(period.range_filter()),
        anterior=_plays_subquery(period.previous_filter()),
        hoy=_plays_subquery(Q(dia=period.today)),
        total=_plays_subquery(Q()),
    )


def ranking(period):
    """Puesto de cada video con reproducciones en el período: {video_id: puesto}."""
    rows = (
        ReproduccionesDiarias.objects.filter(period.range_filter()).values("video_id")
        .annotate(suma=Sum("total")).filter(suma__gt=0).order_by("-suma", "-video_id")
        .values_list("video_id", flat=True)
    )
    return {video_id: position for position, video_id in enumerate(rows, start=1)}


def clicks_since():
    """Primer día con clics diarios registrados; antes de esa fecha no hay datos por día."""
    return ReproduccionesDiarias.objects.filter(aperturas__gt=0).aggregate(primero=Min("dia"))["primero"]


def daily_series(period, video=None, since=None):
    """Una fila por día del período: (día, reproducciones válidas, clics o None si aún no se medían)."""
    rows = ReproduccionesDiarias.objects.filter(period.range_filter())
    if video is not None:
        rows = rows.filter(video=video)
    totals = {
        row["dia"]: (row["plays"], row["clicks"])
        for row in rows.values("dia").annotate(plays=Sum("total"), clicks=Sum("aperturas"))
    }
    series = []
    for offset in range(period.days):
        day = period.start + timedelta(days=offset)
        plays, clicks = totals.get(day, (0, 0))
        series.append((day, plays, clicks if since and day >= since else None))
    return series


def _nice_ceiling(value):
    """Tope del eje: cuatro divisiones iguales con un paso entero y redondo (1, 2, 2,5, 3 o 5 × 10ⁿ)."""
    needed = max(value, 1) / 4
    magnitude = 1
    while True:
        for factor in (1, 2, 2.5, 3, 5):
            step = factor * magnitude
            if step == int(step) and step >= needed:
                return int(step) * 4
        magnitude *= 10


def bar_chart(series):
    """Geometría SVG: barras de reproducciones válidas con extremo redondeado y una línea de clics."""
    plays = [value for _, value, _ in series]
    clicks = [value for _, _, value in series if value is not None]
    top = _nice_ceiling(max(plays + clicks, default=0))
    plot_width = CHART_WIDTH - CHART_PAD_LEFT - CHART_PAD_RIGHT
    plot_height = CHART_HEIGHT - CHART_PAD_TOP - CHART_PAD_BOTTOM
    baseline = CHART_PAD_TOP + plot_height
    slot = plot_width / len(series)
    width = min(BAR_MAX, max(2, slot - 2))
    radius = min(BAR_RADIUS, width / 2)

    def y_for(value):
        return baseline - plot_height * value / top

    bars, segments, segment, points = [], [], [], []
    for index, (day, value, day_clicks) in enumerate(series):
        x = CHART_PAD_LEFT + index * slot + (slot - width) / 2
        center = CHART_PAD_LEFT + index * slot + slot / 2
        bar = {
            "day": day,
            "value": value,
            "clicks": day_clicks,
            "rate": click_rate(value, day_clicks),
            "hit_x": round(CHART_PAD_LEFT + index * slot, 2),
            "hit_width": round(slot, 2),
            "path": "",
        }
        if value:
            height = plot_height * value / top
            r = min(radius, height)
            y = baseline - height
            bar["path"] = (
                f"M{x:.2f},{baseline:.2f}V{y + r:.2f}Q{x:.2f},{y:.2f} {x + r:.2f},{y:.2f}"
                f"H{x + width - r:.2f}Q{x + width:.2f},{y:.2f} {x + width:.2f},{y + r:.2f}V{baseline:.2f}Z"
            )
        bars.append(bar)
        if day_clicks is None:
            if segment:
                segments.append(segment)
            segment = []
            continue
        point = (round(center, 2), round(y_for(day_clicks), 2))
        segment.append(point)
        points.append(point)
    if segment:
        segments.append(segment)

    line = " ".join(
        "M" + " L".join(f"{x},{y}" for x, y in seg) for seg in segments
    )
    ticks = [
        {"value": top * step // 4, "y": round(baseline - plot_height * step / 4, 2)}
        for step in range(5)
    ]
    labels = []
    for index in sorted({0, len(series) // 2, len(series) - 1}):
        anchor = "start" if index == 0 else "end" if index == len(series) - 1 else "middle"
        x = CHART_PAD_LEFT + index * slot + (slot / 2 if anchor == "middle" else 0 if anchor == "start" else slot)
        labels.append({"text": f"{series[index][0]:%d/%m}", "x": round(x, 2), "anchor": anchor})

    return {
        "width": CHART_WIDTH,
        "height": CHART_HEIGHT,
        "left": CHART_PAD_LEFT,
        "right": CHART_WIDTH - CHART_PAD_RIGHT,
        "top": CHART_PAD_TOP,
        "plot_height": plot_height,
        "baseline": baseline,
        "label_y": CHART_HEIGHT - 8,
        "bars": bars,
        "clicks_line": line,
        # Con pocos días los puntos ayudan a leer cada valor; con muchos saturan la línea.
        "clicks_points": points if len(series) <= 31 else [],
        "has_clicks": bool(clicks),
        "ticks": ticks,
        "labels": labels,
        "empty": not any(plays) and not any(clicks),
    }


def _period_links(period):
    return [{"days": days, "current": days == period.days} for days in PERIODS]


# ---------------------------------------------------------------------------
# Vistas
# ---------------------------------------------------------------------------

@require_safe
@studio_required
def performance(request):
    require_model_perm(request.user, "view", Videos)
    period = Period.from_request(request)

    playback = ReproduccionesDiarias.objects.aggregate(
        periodo=Sum("total", filter=period.range_filter()),
        anterior=Sum("total", filter=period.previous_filter()),
        hoy=Sum("total", filter=Q(dia=period.today)),
        historico=Sum("total"),
        primer_dia=Min("dia", filter=Q(total__gt=0)),
        clics_periodo=Sum("aperturas", filter=period.range_filter()),
        activos=Count("video", filter=period.range_filter() & Q(total__gt=0), distinct=True),
    )
    period_total = playback["periodo"] or 0
    previous_total = playback["anterior"] or 0
    all_time = playback["historico"] or 0
    published = Videos.objects.publicos()
    catalog = published.aggregate(videos=Count("pk"), clics=Sum("visitas"))
    clicks = catalog["clics"] or 0

    query = request.GET.get("q", "").strip()[:100]
    order = request.GET.get("orden", "periodo")
    if order not in ORDERINGS:
        order = "periodo"
    videos = with_period_stats(published.only("pk", "nombre", "miniatura", "visitas", "duracion_segundos"), period)
    if query:
        videos = videos.filter(nombre__icontains=query)
    ordered = _by_change(videos) if order == "variacion" else videos.order_by(*ORDERINGS[order][1])
    page = Paginator(ordered, PAGE_SIZE).get_page(request.GET.get("page"))

    positions = ranking(period)
    rows = []
    for video in page:
        rows.append({
            "video": video,
            "puesto": positions.get(video.pk),
            "cuota": round(video.periodo * 100 / period_total) if period_total else 0,
            "variacion": change_label(video.periodo, video.anterior),
            "tono": change_tone(video.periodo, video.anterior),
            "tasa": click_rate(video.total, video.visitas),
        })

    since = clicks_since()
    series = daily_series(period, since=since)
    context = {
        "period": period,
        "period_links": _period_links(period),
        "kpis": {
            "periodo": period_total,
            "variacion": change_label(period_total, previous_total),
            "tono": change_tone(period_total, previous_total),
            "anterior": previous_total,
            "hoy": playback["hoy"] or 0,
            "media": round(period_total / period.days),
            "activos": playback["activos"],
            "videos": catalog["videos"],
            "total": all_time,
            "primer_dia": playback["primer_dia"],
            "clics": clicks,
            "tasa": click_rate(all_time, clicks),
            "clics_periodo": playback["clics_periodo"] or 0,
            "clics_desde": since,
        },
        "chart": bar_chart(series),
        "series": series,
        "rows": rows,
        "page": page,
        "query": query,
        "order": order,
        "order_label": ORDERINGS[order][0],
        "orderings": [(key, label) for key, (label, _) in ORDERINGS.items()],
    }
    return render(request, "studio/rendimiento.html", context)


def _by_change(videos):
    """Ordena por variación frente al período anterior. Se hace en Python porque la regla
    (los nuevos con reproducciones primero) no cabe en un ORDER BY simple y el catálogo es pequeño."""
    def key(video):
        change = change_percent(video.periodo, video.anterior)
        # Nuevos con reproducciones arriba, luego mayor variación, y sin datos al final.
        if change is None:
            return (2 if video.periodo else 0, 0, video.periodo, video.pk)
        return (1, change, video.periodo, video.pk)
    return sorted(videos, key=key, reverse=True)


@require_safe
@studio_required
def performance_video(request, video_id):
    require_model_perm(request.user, "view", Videos)
    period = Period.from_request(request)
    video = get_object_or_404(with_period_stats(Videos.objects.all(), period), pk=video_id)

    days = ReproduccionesDiarias.objects.filter(video=video)
    best = days.filter(period.range_filter(), total__gt=0).order_by("-total", "-dia").first()
    best_ever = days.filter(total__gt=0).order_by("-total", "-dia").first()
    active_days = days.filter(period.range_filter(), total__gt=0).count()
    first_record = ReproduccionesDiarias.objects.filter(total__gt=0).aggregate(primer=Min("dia"))["primer"]
    last_play = days.filter(total__gt=0).aggregate(ultimo=Max("dia"))["ultimo"]

    catalog_period = ReproduccionesDiarias.objects.filter(period.range_filter()).aggregate(suma=Sum("total"))["suma"] or 0
    published_count = Videos.objects.publicos().count()
    catalog_average = catalog_period / published_count if published_count else 0
    positions = ranking(period)

    published_on = timezone.localtime(video.fecha_publicacion).date() if video.fecha_publicacion else None
    measured_since = max(filter(None, [published_on, first_record]), default=None)
    measured_days = (period.today - measured_since).days + 1 if measured_since else 0

    since = clicks_since()
    series = daily_series(period, video, since=since)
    context = {
        "period": period,
        "period_links": _period_links(period),
        "video": video,
        "is_public": Videos.objects.publicos().filter(pk=video.pk).exists(),
        "can_change": has_model_perm(request.user, "change", Videos),
        "kpis": {
            "periodo": video.periodo,
            "variacion": change_label(video.periodo, video.anterior),
            "tono": change_tone(video.periodo, video.anterior),
            "anterior": video.anterior,
            "hoy": video.hoy,
            "media": decimal_label(video.periodo / period.days),
            "puesto": positions.get(video.pk),
            "ranqueados": len(positions),
            "cuota": decimal_label(video.periodo * 100 / catalog_period) if catalog_period else "0",
            "activos": active_days,
            "mejor": best,
            "mejor_historico": best_ever,
            "total": video.total,
            "clics": video.visitas,
            "tasa": click_rate(video.total, video.visitas),
            "clics_periodo": sum(clicks or 0 for _, _, clicks in series),
            "clics_desde": since,
            "ultimo": last_play,
            "publicado": published_on,
            "dias_publicado": (period.today - published_on).days if published_on else None,
            "media_historica": decimal_label(video.total / measured_days) if measured_days else "0",
            "media_catalogo": decimal_label(catalog_average),
            "versus": (change_label(video.periodo, catalog_average).replace("Sin cambio", "En la media")
                       if catalog_average else "—"),
            "versus_tono": change_tone(video.periodo, catalog_average),
        },
        "chart": bar_chart(series),
        "series": series,
    }
    return render(request, "studio/rendimiento_video.html", context)
