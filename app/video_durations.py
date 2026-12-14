import json
import subprocess
from typing import NamedTuple
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from botocore.exceptions import BotoCoreError, ClientError
from django.core.exceptions import SuspiciousOperation
from django.core.files.uploadedfile import TemporaryUploadedFile
from storages.backends.s3 import S3Storage


PROBE_TIMEOUT_SECONDS = 30
MAX_DURATION_SECONDS = 2_147_483_647


class VideoDurationError(Exception):
    """A duration could not be read. Messages are safe to show to operators."""


class VideoProbe(NamedTuple):
    duracion: int
    vertical: bool


def _is_vertical(stream):
    """Compara el cuadro tal como se reproduce: una rotación de 90° intercambia ancho y alto."""
    if not isinstance(stream, dict):
        return False
    try:
        width, height = int(stream["width"]), int(stream["height"])
    except (KeyError, TypeError, ValueError):
        return False
    tags = stream.get("tags")
    rotation = tags.get("rotate") if isinstance(tags, dict) else None
    for side_data in stream.get("side_data_list") or ():
        if isinstance(side_data, dict):
            rotation = side_data.get("rotation", rotation)
    try:
        if round(float(rotation or 0)) % 180 == 90:
            width, height = height, width
    except (TypeError, ValueError):
        pass
    return height > width


def mp4_input_options(*, remote=False):
    """Opciones de entrada de FFmpeg que limitan el acceso al MP4 indicado."""
    if remote:
        source_options = [
            "-protocol_whitelist", "https,tls,tcp",
            "-tls_verify", "1",
            "-seekable", "1",
            "-rw_timeout", "5000000",
        ]
    else:
        source_options = ["-protocol_whitelist", "file"]
    return [*source_options, "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]


def _probe_video(source, *, remote=False):
    command = [
        "ffprobe", "-v", "error", *mp4_input_options(remote=remote),
        "-select_streams", "V",
        "-show_entries", "format=duration:stream=codec_type,width,height:stream_tags=rotate:stream_side_data=rotation",
        "-of", "json", "-i", str(source),
    ]

    try:
        result = subprocess.run(
            command, check=True, capture_output=True, stdin=subprocess.DEVNULL,
            timeout=PROBE_TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        raise VideoDurationError("ffprobe no está disponible para calcular la duración.") from None
    except subprocess.TimeoutExpired:
        raise VideoDurationError("Se agotó el tiempo para calcular la duración del MP4.") from None
    except (OSError, subprocess.CalledProcessError):
        # Process errors may contain a signed S3 URL. Report only a stable message.
        raise VideoDurationError("No se pudo leer el archivo MP4.") from None

    try:
        metadata = json.loads(result.stdout)
        duration = Decimal(metadata["format"]["duration"])
        streams = metadata["streams"]
    except (ValueError, InvalidOperation, KeyError, TypeError):
        raise VideoDurationError("No se pudo leer la duración del archivo MP4.") from None

    if not streams or not duration.is_finite() or not 0 < duration <= MAX_DURATION_SECONDS:
        raise VideoDurationError("El archivo MP4 debe tener una pista de video y una duración válida.")

    return VideoProbe(max(1, int(duration)), _is_vertical(streams[0]))


def _probe_duration(source, *, remote=False):
    return _probe_video(source, remote=remote).duracion


def read_uploaded_video_probe(upload):
    """Duración y orientación de un MP4 recién cargado, con una sola lectura de ffprobe."""
    try:
        upload.seek(0)
        if isinstance(upload, TemporaryUploadedFile):
            return _probe_video(upload.temporary_file_path())

        with TemporaryDirectory(prefix="soplax-video-") as directory:
            path = Path(directory) / "video.mp4"
            with path.open("wb") as file:
                for chunk in upload.chunks():
                    file.write(chunk)
            return _probe_video(path)
    except OSError:
        raise VideoDurationError("No se pudo leer el archivo de video cargado.") from None
    finally:
        upload.seek(0)


def read_uploaded_video_duration(upload):
    return read_uploaded_video_probe(upload).duracion


def stored_video_source(storage, name, *, expire=2 * PROBE_TIMEOUT_SECONDS):
    """Devuelve la ruta local o la URL firmada de S3 de un MP4 guardado, y si es remota."""
    remote = isinstance(storage, S3Storage)
    try:
        if remote:
            source = storage.url(name, expire=expire, http_method="GET")
            if urlsplit(source).scheme != "https":
                raise VideoDurationError("La URL del video en S3 debe usar HTTPS.")
        else:
            source = storage.path(name)
    except (BotoCoreError, ClientError, NotImplementedError, OSError, SuspiciousOperation, ValueError):
        raise VideoDurationError("No se pudo acceder al archivo de video guardado.") from None
    return source, remote


def read_local_video_duration(path):
    return _probe_duration(path)


def read_stored_video_probe(storage, name):
    source, remote = stored_video_source(storage, name)
    return _probe_video(source, remote=remote)


def read_stored_video_duration(storage, name):
    return read_stored_video_probe(storage, name).duracion
