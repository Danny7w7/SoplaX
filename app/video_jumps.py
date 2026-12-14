"""Saltos en vez de imagen congelada.

Un MP4 armado con segmentos HLS perdidos conserva los tiempos originales: la muestra anterior al
hueco dura todo el tramo que falta, así que el reproductor deja la imagen quieta y el audio mudo.
Cuando el hueco está en todas las pistas (se perdió el segmento entero), basta con acortar esa
muestra en la tabla de tiempos (`stts`) de cada pista para que el video salte directo al tramo
siguiente, como un corte de edición. Imagen y audio se mueven lo mismo, así que siguen en sincronía.

Solo cambian unos campos del `moov` sin cambiar su tamaño: el `mdat` y todos los desplazamientos
quedan intactos. Un hueco que solo está en la imagen (el audio sigue) no se puede cerrar sin
descuadrar el audio: se informa como imagen congelada.
"""
import struct
from dataclasses import dataclass

from django.conf import settings

from .video_timeline import MAX_SAMPLE_SECONDS, VideoTimelineError, _boxes, _child, moov_body_start


# Un hueco de la imagen y otro del audio son el mismo segmento perdido si el contenido vuelve
# a la vez en ambas pistas, con esta tolerancia.
PAIR_TOLERANCE_SECONDS = 0.5


class VideoJumpError(Exception):
    """El MP4 no se puede reparar con saltos. Los mensajes se pueden mostrar al equipo."""


@dataclass(frozen=True)
class Cut:
    """Un corte en la línea de tiempo del video ya reparado."""

    start: float
    seconds: float


@dataclass(frozen=True)
class JumpPlan:
    # Duración actual del MP4, antes de reparar.
    duration: float
    # Saltos que deja la reparación (posición en la línea de tiempo reparada, segundos quitados).
    jumps: tuple = ()
    # Huecos solo de la imagen: siguen como imagen congelada.
    freezes: tuple = ()
    # Huecos solo del audio: la imagen sigue y el audio queda mudo.
    silences: tuple = ()
    # (posición dentro del moov, bytes nuevos) para cerrar los saltos.
    patches: tuple = ()
    has_audio: bool = True
    # Huecos que se cierran, en la línea de tiempo actual (antes de reparar).
    closed: tuple = ()

    @property
    def removed(self):
        return round(sum(jump.seconds for jump in self.jumps), 3)

    @property
    def repaired_duration(self):
        return round(self.duration - self.removed, 3)

    def to_repaired(self, moment):
        """Posición en la línea de tiempo reparada de un instante de la actual."""
        return round(moment - sum(cut.seconds for cut in self.closed if cut.start < moment), 3)

    def merge_jumps(self, existing):
        """Saltos ya registrados (de la línea actual) más los nuevos, en la línea reparada."""
        moved = [Cut(self.to_repaired(cut.start), cut.seconds) for cut in existing]
        return tuple(sorted([*moved, *self.jumps], key=lambda cut: cut.start))

    def apply(self, moov):
        patched = bytearray(moov)
        for position, data in self.patches:
            patched[position:position + len(data)] = data
        return bytes(patched)


@dataclass
class _Gap:
    entry: int
    count: int
    delta: int
    start: float
    resume: float
    extra: float | None
    frozen: float


@dataclass
class _Track:
    kind: bytes
    timescale: int
    normal: int
    gaps: list
    mdhd: int
    tkhd: int
    elst: tuple | None


def _version_offset(data, body, v0, v1):
    return body + (v0 if data[body] == 0 else v1)


def _read_uint(data, position, wide):
    return struct.unpack(">Q" if wide else ">I", data[position:position + (8 if wide else 4)])[0]


def _pack_uint(value, wide):
    if value < 0:
        raise VideoJumpError("La reparación dejaría una duración negativa en el índice del MP4.")
    return struct.pack(">Q" if wide else ">I", value)


def _parse_track(data, start, end):
    handler = _child(data, start, end, b"mdia", b"hdlr")
    header = _child(data, start, end, b"mdia", b"mdhd")
    track_header = _child(data, start, end, b"tkhd")
    stts = _child(data, start, end, b"mdia", b"minf", b"stbl", b"stts")
    if not handler or not header or not track_header or not stts:
        raise VideoJumpError("El índice del MP4 tiene una pista incompleta.")
    kind = data[handler[0] + 8:handler[0] + 12]
    timescale = _read_uint(data, _version_offset(data, header[0], 12, 20), False)
    if not timescale:
        raise VideoJumpError("El índice del MP4 no tiene escala de tiempo.")

    count = _read_uint(data, stts[0] + 4, False)
    if stts[0] + 8 + count * 8 > stts[1]:
        raise VideoTimelineError("El índice del MP4 está dañado.")
    entries = []
    position = 0
    weights = {}
    for index in range(count):
        offset = stts[0] + 8 + index * 8
        samples, delta = struct.unpack(">II", data[offset:offset + 8])
        entries.append((offset, samples, delta, position))
        weights[delta] = weights.get(delta, 0) + samples
        position += samples * delta
    normal = max(weights, key=weights.get) if weights else 0

    gaps = []
    for offset, samples, delta, begin in entries:
        if samples and delta > MAX_SAMPLE_SECONDS * timescale:
            # Solo una muestra larga se puede acortar sin dividir la entrada (y cambiar el tamaño).
            extra = (delta - normal) / timescale if samples == 1 and delta > normal else None
            gaps.append(_Gap(
                entry=offset, count=samples, delta=delta, start=begin / timescale,
                resume=(begin + samples * delta) / timescale, extra=extra,
                frozen=samples * (delta - normal) / timescale,
            ))

    edits = _child(data, start, end, b"edts", b"elst")
    return _Track(
        kind=kind, timescale=timescale, normal=normal, gaps=gaps, mdhd=header[0], tkhd=track_header[0],
        elst=edits,
    )


def plan_jumps(moov):
    """Calcula qué huecos de un MP4 se pueden convertir en saltos y cómo editar su índice."""
    try:
        return _plan(moov)
    except (struct.error, IndexError):
        raise VideoTimelineError("El índice del MP4 está dañado.") from None


def _plan(moov):
    body = moov_body_start(moov)
    movie = _child(moov, body, len(moov), b"mvhd")
    if not movie:
        raise VideoTimelineError("El índice del MP4 no tiene cabecera.")
    movie_timescale = _read_uint(moov, _version_offset(moov, movie[0], 12, 20), False)
    movie_duration_at = _version_offset(moov, movie[0], 16, 24)
    movie_wide = moov[movie[0]] != 0
    if not movie_timescale:
        raise VideoTimelineError("El índice del MP4 no tiene escala de tiempo.")
    duration = _read_uint(moov, movie_duration_at, movie_wide) / movie_timescale

    tracks = [_parse_track(moov, start, end) for kind, start, end in _boxes(moov, body, len(moov)) if kind == b"trak"]
    video = next((track for track in tracks if track.kind == b"vide"), None)
    if video is None:
        raise VideoTimelineError("El MP4 no tiene una pista de video en su índice.")
    others = [track for track in tracks if track is not video]
    audio = [track for track in others if track.kind == b"soun"]

    # Un hueco se cierra solo si todas las pistas lo tienen: así nada se desincroniza.
    closable = []
    freezes = []
    for gap in video.gaps:
        matches = {id(video): gap}
        for track in others:
            near = [other for other in track.gaps if abs(other.resume - gap.resume) <= PAIR_TOLERANCE_SECONDS]
            if near:
                matches[id(track)] = near[0]
        if len(matches) == len(tracks) and all(match.extra is not None for match in matches.values()):
            closable.append((gap, min(match.extra for match in matches.values()), matches))
        else:
            freezes.append(gap)
    paired = {id(match) for _, _, matches in closable for match in matches.values()}
    silences = [gap for track in audio for gap in track.gaps if id(gap) not in paired]
    if closable and len(audio) != len(others):
        raise VideoJumpError("El MP4 tiene pistas que no son de imagen ni de audio; no se repara solo.")

    patches = []
    total = sum(seconds for _, seconds, _ in closable)
    video_ticks = {}
    for track in tracks:
        cumulative_seconds = 0.0
        cumulative_ticks = 0
        for gap, seconds, matches in closable:
            cumulative_seconds += seconds
            ticks = round(cumulative_seconds * track.timescale) - cumulative_ticks
            cumulative_ticks += ticks
            match = matches[id(track)]
            patches.append((match.entry + 4, _pack_uint(match.delta - ticks, False)))
            if track is video:
                video_ticks[id(gap)] = ticks
        if not cumulative_ticks:
            continue
        duration_at = _version_offset(moov, track.mdhd, 16, 24)
        wide = moov[track.mdhd] != 0
        patches.append((duration_at, _pack_uint(_read_uint(moov, duration_at, wide) - cumulative_ticks, wide)))
        movie_ticks = round(total * movie_timescale)
        duration_at = _version_offset(moov, track.tkhd, 20, 28)
        wide = moov[track.tkhd] != 0
        patches.append((duration_at, _pack_uint(_read_uint(moov, duration_at, wide) - movie_ticks, wide)))
        if track.elst:
            patches += _edit_list_patches(moov, track.elst[0], movie_ticks)
    if closable:
        patches.append((movie_duration_at, _pack_uint(_read_uint(moov, movie_duration_at, movie_wide)
                                                      - round(total * movie_timescale), movie_wide)))

    def removed_before(moment):
        return sum(seconds for gap, seconds, _ in closable if gap.start < moment)

    jumps = tuple(
        Cut(
            start=round(gap.start - removed_before(gap.start) + (gap.delta - video_ticks[id(gap)]) / video.timescale, 3),
            seconds=round(seconds, 3),
        )
        for gap, seconds, _ in closable
    )
    return JumpPlan(
        duration=round(duration, 3),
        jumps=jumps,
        freezes=tuple(Cut(round(gap.start - removed_before(gap.start), 3), round(gap.frozen, 3)) for gap in freezes),
        silences=tuple(Cut(round(gap.start - removed_before(gap.start), 3), round(gap.frozen, 3)) for gap in silences),
        patches=tuple(patches),
        has_audio=bool(audio),
        closed=tuple(Cut(round(gap.start, 3), round(seconds, 3)) for gap, seconds, _ in closable),
    )


def _edit_list_patches(moov, body, movie_ticks):
    """Acorta el único tramo con contenido de la lista de edición de una pista."""
    version = moov[body]
    count = _read_uint(moov, body + 4, False)
    wide = version != 0
    size = 8 if wide else 4
    step = 2 * size + 4
    media = []
    for index in range(count):
        entry = body + 8 + index * step
        media_time = struct.unpack(">q" if wide else ">i", moov[entry + size:entry + 2 * size])[0]
        if media_time != -1:
            media.append(entry)
    if len(media) != 1:
        raise VideoJumpError("La lista de edición del MP4 tiene varios tramos; no se repara sola.")
    entry = media[0]
    return [(entry, _pack_uint(_read_uint(moov, entry, wide) - movie_ticks, wide))]


def jumps_as_list(jumps):
    return [[cut.start, cut.seconds] for cut in jumps]


def jumps_from_list(values):
    """Saltos guardados en la base de datos como [[inicio, segundos], ...]."""
    cuts = []
    for value in values or ():
        try:
            start, seconds = value
            cuts.append(Cut(float(start), float(seconds)))
        except (TypeError, ValueError):
            continue
    return tuple(cuts)


@dataclass(frozen=True)
class JumpPolicy:
    """Límite a partir del cual un video deja de ser disfrutable por sus cortes."""

    max_cuts: int
    max_lost_percent: float
    max_frozen_seconds: float

    @classmethod
    def from_settings(cls):
        return cls(
            max_cuts=settings.VIDEO_CORTES_MAXIMOS,
            max_lost_percent=settings.VIDEO_PERDIDA_MAXIMA_PORCENTAJE,
            max_frozen_seconds=settings.VIDEO_CONGELADO_MAXIMO_SEGUNDOS,
        )

    def problems(self, *, duration, jumps=(), freezes=(), silences=()):
        """Motivos por los que el video no es disfrutable. `duration` es la del video reparado."""
        problems = []
        cuts = len(jumps) + len(freezes) + len(silences)
        if cuts > self.max_cuts:
            problems.append(f"{cuts} cortes (máximo {self.max_cuts})")
        lost = sum(jump.seconds for jump in jumps)
        original = duration + lost
        if original > 0 and 100 * lost / original > self.max_lost_percent:
            problems.append(
                f"le falta el {100 * lost / original:.1f} % del contenido ({lost:.0f} s; máximo {self.max_lost_percent:g} %)"
            )
        frozen = sum(freeze.seconds for freeze in freezes)
        if frozen > self.max_frozen_seconds:
            problems.append(f"{frozen:.0f} s de imagen congelada (máximo {self.max_frozen_seconds:g} s)")
        return problems
