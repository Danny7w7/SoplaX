"""Vistas previas cortas que se reproducen al pasar el cursor por una miniatura."""
import logging
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.core.files import File
from django.db import DatabaseError, router, transaction

from .models import Videos
from .video_durations import (
    VideoDurationError,
    mp4_input_options,
    read_stored_video_duration,
    stored_video_source,
)
from .video_jumps import jumps_from_list
from .video_timeline import VideoTimelineError, read_local_timeline, read_stored_timeline


logger = logging.getLogger(__name__)
PREVIEW_QUEUE = "video_previews"
PREVIEW_TIMEOUT_SECONDS = 240
# Una lectura cortada del MP4 remoto puede dejar tramos sin fotogramas: se repite una vez.
PREVIEW_ATTEMPTS = 2
PREVIEW_JOB_TIMEOUT_SECONDS = 600
PREVIEW_HEIGHT = 360
PREVIEW_FPS = 24
CLIP_POSITIONS = (0.1, 0.3, 0.5, 0.7, 0.9)
CLIP_SECONDS = 2
SINGLE_CLIP_MAX_SECONDS = 10
SINGLE_CLIP_BELOW_SECONDS = 12
# Distancia mínima entre un tramo de la vista previa y un hueco del MP4 original.
GAP_MARGIN_SECONDS = 0.5
# Una vista previa válida dura lo que suman sus tramos, con esta tolerancia.
DURATION_TOLERANCE_SECONDS = 0.5
# Imagen quieta más larga que esto en la vista previa: la reproducción parece pausada.
FREEZE_MIN_SECONDS = 1
FREEZE_NOISE = "-60dB"
FREEZE_TIMEOUT_SECONDS = 60
FREEZE_EVENT = re.compile(rb"lavfi\.freezedetect\.freeze_(start|end): ([0-9.]+)")


class VideoPreviewError(Exception):
    """No se pudo crear la vista previa. Los mensajes se pueden mostrar al equipo."""


def _nearest_safe_start(target, blocked, latest_start):
    """Inicio más cercano a `target` cuyo tramo no toca ningún intervalo bloqueado."""
    def is_safe(start):
        return all(start + CLIP_SECONDS <= low or start >= high for low, high in blocked)

    candidates = {target}
    for low, high in blocked:
        candidates.update((high, low - CLIP_SECONDS))
    safe = [
        round(start, 3) for start in candidates
        if 0 <= start <= latest_start and is_safe(start)
    ]
    return min(safe, key=lambda start: (abs(start - target), start)) if safe else target


def preview_clips(duration, gaps=()):
    """Devuelve los tramos (inicio, duración) en segundos que forman la vista previa.

    `gaps` son los saltos (inicio, segundos) del MP4 original: los tramos se mueven al punto
    más cercano en el que no muestran una imagen congelada.
    """
    if duration < SINGLE_CLIP_BELOW_SECONDS:
        return [(0, min(duration, SINGLE_CLIP_MAX_SECONDS))]
    latest_start = duration - CLIP_SECONDS
    blocked = [
        (start - GAP_MARGIN_SECONDS, start + length + GAP_MARGIN_SECONDS) for start, length in gaps
    ]
    return [
        (_nearest_safe_start(min(round(duration * position, 3), latest_start), blocked, latest_start), CLIP_SECONDS)
        for position in CLIP_POSITIONS
    ]


def expected_preview_seconds(duration):
    return sum(length for _, length in preview_clips(duration))


def low_priority_prefix():
    """Baja la prioridad de CPU y disco de FFmpeg para que la web siempre tenga recursos."""
    prefix = []
    if shutil.which("nice"):
        prefix += ["nice", "-n", "19"]
    if shutil.which("ionice"):
        prefix += ["ionice", "-c", "3", "-t"]
    return prefix


def preview_command(source, clips, output_path, *, remote=False):
    inputs = []
    filters = []
    for index, (start, length) in enumerate(clips):
        inputs += [
            *mp4_input_options(remote=remote), "-threads", "1", "-ss", str(start), "-t", str(length), "-i", str(source),
        ]
        # `trim` fija la duración de cada tramo: FPS nunca puede rellenarlo con un fotograma repetido.
        filters.append(
            f"[{index}:v:0]scale=-2:{PREVIEW_HEIGHT},fps={PREVIEW_FPS},trim=duration={length},"
            f"setpts=PTS-STARTPTS,setsar=1,format=yuv420p[v{index}]"
        )
    labels = "".join(f"[v{index}]" for index in range(len(clips)))
    filters.append(f"{labels}concat=n={len(clips)}:v=1:a=0[preview]")
    return [
        *low_priority_prefix(),
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        *inputs,
        "-filter_complex_threads", "1", "-filter_complex", ";".join(filters),
        "-map", "[preview]", "-an", "-sn", "-dn",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-profile:v", "main",
        "-threads", "1", "-movflags", "+faststart", "-f", "mp4", str(output_path),
    ]


def frozen_spans(path, duration):
    """Duración en segundos de cada tramo con la imagen quieta en una vista previa local."""
    command = [
        *low_priority_prefix(),
        "ffmpeg", "-nostdin", "-v", "info", *mp4_input_options(), "-threads", "1", "-i", str(path),
        "-map", "0:v:0", "-filter_threads", "1", "-vf", f"freezedetect=n={FREEZE_NOISE}:d={FREEZE_MIN_SECONDS}",
        "-f", "null", "-",
    ]
    try:
        result = subprocess.run(
            command, check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=FREEZE_TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        raise VideoPreviewError("ffmpeg no está disponible para revisar la vista previa.") from None
    except subprocess.TimeoutExpired:
        raise VideoPreviewError("Se agotó el tiempo para revisar la vista previa.") from None
    except (OSError, subprocess.CalledProcessError):
        raise VideoPreviewError("No se pudo decodificar la vista previa.") from None
    spans = []
    start = None
    for event, value in FREEZE_EVENT.findall(result.stderr):
        if event == b"start":
            start = float(value)
        elif start is not None:
            spans.append(round(float(value) - start, 2))
            start = None
    if start is not None:
        # Un congelado que llega hasta el final no tiene evento de cierre.
        spans.append(round(duration - start, 2))
    return [seconds for seconds in spans if seconds >= FREEZE_MIN_SECONDS]


def preview_problems(path, video_duration):
    """Motivos por los que una vista previa local no sirve. Lista vacía si está bien."""
    try:
        timeline = read_local_timeline(path)
    except VideoTimelineError:
        return ["no es un MP4 válido"]
    problems = []
    expected = expected_preview_seconds(video_duration)
    if abs(timeline.video.duration - expected) > DURATION_TOLERANCE_SECONDS:
        problems.append(f"dura {timeline.video.duration:g} s en vez de {expected:g} s")
    frozen = frozen_spans(path, timeline.video.duration)
    if frozen:
        problems.append("imagen congelada " + ", ".join(f"{seconds:g} s" for seconds in frozen))
    return problems


def _run_preview_command(command):
    try:
        subprocess.run(
            command, check=True, capture_output=True, stdin=subprocess.DEVNULL,
            timeout=PREVIEW_TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        raise VideoPreviewError("ffmpeg no está disponible para crear la vista previa.") from None
    except subprocess.TimeoutExpired:
        raise VideoPreviewError("Se agotó el tiempo para crear la vista previa.") from None
    except (OSError, subprocess.CalledProcessError):
        # La salida de FFmpeg puede incluir la URL firmada de S3. Solo se informa un mensaje fijo.
        raise VideoPreviewError("No se pudo crear la vista previa del MP4.") from None


def build_preview(source, duration, output_path, *, remote=False, gaps=()):
    command = preview_command(source, preview_clips(duration, gaps), output_path, remote=remote)
    for attempt in range(1, PREVIEW_ATTEMPTS + 1):
        _run_preview_command(command)
        # Solo una vista previa comprobada reemplaza a la anterior.
        problems = preview_problems(output_path, duration)
        if not problems:
            return
        logger.warning("Vista previa descartada en el intento %s: %s.", attempt, "; ".join(problems))
    raise VideoPreviewError("La vista previa generada no es válida: " + "; ".join(problems) + ".")


def discard_preview_file(name, *, using=None):
    """Borra un archivo de vista previa si ningún video lo usa. Devuelve False si falló."""
    if not name:
        return True
    using = using or router.db_for_write(Videos)
    storage = Videos._meta.get_field("preview").storage
    try:
        if Videos.objects.using(using).filter(preview=name).exists():
            return True
        storage.delete(name)
    except Exception:
        logger.exception("No se pudo eliminar la vista previa %s.", name)
        return False
    return True


def generate_video_preview(video_id, video_key):
    """Crea y guarda la vista previa del MP4 `video_key`. Devuelve su nombre, o None si el video cambió."""
    using = router.db_for_write(Videos)
    videos = Videos.objects.using(using)
    current = videos.filter(pk=video_id, video=video_key).values("duracion_segundos", "preview", "saltos").first()
    if current is None:
        return None

    video_storage = Videos._meta.get_field("video").storage
    preview_field = Videos._meta.get_field("preview")
    duration = current["duracion_segundos"]
    try:
        if not duration:
            duration = read_stored_video_duration(video_storage, video_key)
        source, remote = stored_video_source(
            video_storage, video_key, expire=PREVIEW_ATTEMPTS * PREVIEW_TIMEOUT_SECONDS + 60,
        )
    except VideoDurationError as error:
        raise VideoPreviewError(str(error)) from None
    try:
        gaps = read_stored_timeline(video_storage, video_key).video.gaps
    except VideoTimelineError as error:
        # Sin índice legible se usan las posiciones fijas; la validación final sigue aplicando.
        logger.warning("No se pudo leer la línea de tiempo del video %s: %s", video_id, error)
        gaps = ()
    # Un salto (contenido perdido que el video ya no muestra) es un corte brusco: ningún tramo lo cruza.
    gaps = (*gaps, *((cut.start, 0) for cut in jumps_from_list(current["saltos"])))

    name = preview_field.generate_filename(None, f"{uuid4().hex}.mp4")
    with TemporaryDirectory(prefix="soplax-preview-") as directory:
        output_path = Path(directory) / "preview.mp4"
        build_preview(source, duration, output_path, remote=remote, gaps=gaps)
        try:
            with output_path.open("rb") as output:
                stored = preview_field.storage.save(name, File(output), max_length=preview_field.max_length)
        except (BotoCoreError, ClientError, OSError):
            logger.exception("No se pudo guardar la vista previa del video %s.", video_id)
            raise VideoPreviewError("No se pudo guardar la vista previa.") from None

    changes = {"preview": stored}
    if not current["duracion_segundos"]:
        changes["duracion_segundos"] = duration
    try:
        updated = videos.filter(pk=video_id, video=video_key, preview=current["preview"]).update(**changes)
    except DatabaseError:
        discard_preview_file(stored, using=using)
        raise
    if not updated:
        # El video cambió mientras se creaba la vista previa: esta ya no le corresponde.
        discard_preview_file(stored, using=using)
        return None
    discard_preview_file(current["preview"], using=using)
    return stored


def _run_or_enqueue(video_id, video_key):
    # Se ejecuta tras confirmar el video: un fallo aquí nunca debe deshacer la carga ya guardada.
    try:
        if settings.DEVELOPMENT:
            generate_video_preview(video_id, video_key)
            return
        import django_rq

        django_rq.get_queue(PREVIEW_QUEUE, commit_mode="auto").enqueue(
            generate_video_preview,
            video_id,
            video_key,
            description=f"Vista previa del video {video_id}",
            job_timeout=PREVIEW_JOB_TIMEOUT_SECONDS,
            result_ttl=0,
            failure_ttl=7 * 24 * 3600,
        )
    except VideoPreviewError as error:
        logger.warning("No se pudo crear la vista previa del video %s: %s", video_id, error)
    except Exception:
        logger.exception("No se pudo programar la vista previa del video %s.", video_id)


def queue_video_preview(video, *, using=None):
    """Programa la vista previa del MP4 actual cuando se confirme la transacción en curso."""
    if not video.pk or not video.video:
        return
    video_id, video_key = video.pk, video.video.name
    transaction.on_commit(lambda: _run_or_enqueue(video_id, video_key), using=using)
