"""Línea de tiempo de un MP4 leída de su índice (`moov`), sin descargar ni decodificar el video.

Un MP4 armado con segmentos perdidos conserva los tiempos originales: el fotograma anterior al
hueco dura todo el tramo que falta (imagen congelada) y el audio salta. Este módulo encuentra
esos saltos leyendo solo las tablas de tiempos de cada pista.
"""
import struct
from dataclasses import dataclass, field
from urllib.error import URLError
from urllib.request import Request, urlopen

from .video_durations import VideoDurationError, stored_video_source


# Una muestra (fotograma o paquete de audio) que dura más que esto delata contenido perdido.
MAX_SAMPLE_SECONDS = 1.0
MAX_MOOV_BYTES = 64 * 1024 * 1024
MAX_TOP_LEVEL_BOXES = 64
RANGE_TIMEOUT_SECONDS = 20


class VideoTimelineError(Exception):
    """No se pudo leer el índice del MP4. Los mensajes se pueden mostrar al equipo."""


@dataclass(frozen=True)
class TrackTimeline:
    duration: float
    # Saltos (inicio, segundos) en los que una sola muestra ocupa más de MAX_SAMPLE_SECONDS.
    gaps: tuple = ()


@dataclass(frozen=True)
class VideoTimeline:
    video: TrackTimeline | None = None
    audio: TrackTimeline | None = None
    tracks: dict = field(default_factory=dict, compare=False)

    @property
    def gaps(self):
        """Saltos de la imagen y del audio, ordenados por inicio."""
        found = [*(self.video.gaps if self.video else ()), *(self.audio.gaps if self.audio else ())]
        return tuple(sorted(found))


class _LocalReader:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        try:
            self.file = open(self.path, "rb")
            self.file.seek(0, 2)
            self.size = self.file.tell()
        except OSError:
            raise VideoTimelineError("No se pudo abrir el archivo MP4.") from None
        return self

    def __exit__(self, *exc):
        self.file.close()

    def read(self, offset, length):
        self.file.seek(offset)
        return self.file.read(length)


class _RangeReader:
    """Lee tramos de un MP4 remoto con peticiones HTTPS por rango."""

    def __init__(self, url):
        self.url = url
        self.size = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, offset, length):
        if length <= 0:
            return b""
        request = Request(self.url, headers={"Range": f"bytes={offset}-{offset + length - 1}"})
        try:
            with urlopen(request, timeout=RANGE_TIMEOUT_SECONDS) as response:
                if response.status != 206:
                    raise VideoTimelineError("El almacenamiento no aceptó la lectura por rangos del MP4.")
                total = response.headers.get("Content-Range", "").rpartition("/")[2]
                if total.isdigit():
                    self.size = int(total)
                return response.read(length)
        except (URLError, OSError, ValueError):
            # El error puede incluir la URL firmada: solo se informa un mensaje fijo.
            raise VideoTimelineError("No se pudo leer el índice del MP4 guardado.") from None


def _boxes(data, start, end):
    while start + 8 <= end:
        size, kind = struct.unpack(">I4s", data[start:start + 8])
        header = 8
        if size == 1:
            if start + 16 > end:
                return
            size = struct.unpack(">Q", data[start + 8:start + 16])[0]
            header = 16
        elif size == 0:
            size = end - start
        if size < header or start + size > end:
            raise VideoTimelineError("El índice del MP4 está dañado.")
        yield kind, start + header, start + size
        start += size


def _child(data, start, end, *path):
    for kind, body, finish in _boxes(data, start, end):
        if kind == path[0]:
            return (body, finish) if len(path) == 1 else _child(data, body, finish, *path[1:])
    return None


def _track(data, start, end, max_sample_seconds):
    handler = _child(data, start, end, b"mdia", b"hdlr")
    header = _child(data, start, end, b"mdia", b"mdhd")
    stts = _child(data, start, end, b"mdia", b"minf", b"stbl", b"stts")
    if not handler or not header or not stts:
        return None, None
    kind = data[handler[0] + 8:handler[0] + 12]
    version = data[header[0]]
    timescale_at = header[0] + (20 if version == 1 else 12)
    timescale = struct.unpack(">I", data[timescale_at:timescale_at + 4])[0]
    if not timescale:
        raise VideoTimelineError("El índice del MP4 no tiene escala de tiempo.")

    count = struct.unpack(">I", data[stts[0] + 4:stts[0] + 8])[0]
    if stts[0] + 8 + count * 8 > stts[1]:
        raise VideoTimelineError("El índice del MP4 está dañado.")
    limit = max_sample_seconds * timescale
    position = 0
    gaps = []
    for index in range(count):
        samples, delta = struct.unpack(">II", data[stts[0] + 8 + index * 8:stts[0] + 16 + index * 8])
        if delta > limit:
            for sample in range(samples):
                gaps.append((round((position + sample * delta) / timescale, 3), round(delta / timescale, 3)))
        position += samples * delta
    return kind, TrackTimeline(duration=round(position / timescale, 3), gaps=tuple(gaps))


def _read_moov(reader):
    """Devuelve (posición en el archivo, bytes) del índice `moov`."""
    offset = 0
    for _ in range(MAX_TOP_LEVEL_BOXES):
        header = reader.read(offset, 16)
        if len(header) < 8:
            break
        size, kind = struct.unpack(">I4s", header[:8])
        if size == 1:
            if len(header) < 16:
                break
            size = struct.unpack(">Q", header[8:16])[0]
        elif size == 0:
            if reader.size is None:
                break
            size = reader.size - offset
        if size < 8:
            break
        if kind == b"moov":
            if size > MAX_MOOV_BYTES:
                raise VideoTimelineError("El índice del MP4 es demasiado grande.")
            data = reader.read(offset, size)
            if len(data) != size:
                raise VideoTimelineError("El índice del MP4 está incompleto.")
            return offset, data
        offset += size
        if reader.size is not None and offset >= reader.size:
            break
    raise VideoTimelineError("El MP4 no tiene un índice legible.")


def moov_body_start(data):
    """Inicio del contenido de un `moov` leído entero (después de su cabecera)."""
    return 8 if struct.unpack(">I", data[:4])[0] != 1 else 16


def read_timeline(reader, *, max_sample_seconds=MAX_SAMPLE_SECONDS):
    with reader:
        _, data = _read_moov(reader)
    return timeline_from_moov(data, max_sample_seconds=max_sample_seconds)


def timeline_from_moov(data, *, max_sample_seconds=MAX_SAMPLE_SECONDS):
    moov_body = moov_body_start(data)
    tracks = {}
    try:
        for kind, body, finish in _boxes(data, moov_body, len(data)):
            if kind != b"trak":
                continue
            handler, track = _track(data, body, finish, max_sample_seconds)
            if track is not None:
                tracks.setdefault(handler, track)
    except struct.error:
        raise VideoTimelineError("El índice del MP4 está dañado.") from None
    if b"vide" not in tracks:
        raise VideoTimelineError("El MP4 no tiene una pista de video en su índice.")
    return VideoTimeline(video=tracks.get(b"vide"), audio=tracks.get(b"soun"), tracks=tracks)


def read_moov(reader):
    """Lee el índice de un MP4: (posición en el archivo, bytes del `moov`)."""
    with reader:
        return _read_moov(reader)


def read_local_moov(path):
    return read_moov(_LocalReader(path))


def read_local_timeline(path, **options):
    return read_timeline(_LocalReader(path), **options)


def read_stored_timeline(storage, name, **options):
    try:
        source, remote = stored_video_source(storage, name, expire=5 * RANGE_TIMEOUT_SECONDS)
    except VideoDurationError as error:
        raise VideoTimelineError(str(error)) from None
    return read_timeline(_RangeReader(source) if remote else _LocalReader(source), **options)
