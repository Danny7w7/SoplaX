"""Portadas del directorio de categorías: fotogramas de marcadores, elegidas en Studio y miniaturas de respaldo."""
import logging
import random
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import DatabaseError, IntegrityError, router, transaction
from django.db.models import F, Q
from django.utils import timezone

from .metadata_models import nombre_normalizado
from .models import Categoria, EstadoRevision, MarcadorVideo, PortadaCategoria, Videos
from .video_durations import VideoDurationError, mp4_input_options, stored_video_source
from .video_previews import PREVIEW_QUEUE
from .video_uploads import thumbnail_webp_content


logger = logging.getLogger(__name__)
FRAME_POSITIONS = (0.25, 0.5, 0.75)
OPEN_MARKER_SECONDS = 20
MIN_FRAME_GAP_SECONDS = 2
FRAME_HEIGHT = 540
FRAME_TIMEOUT_SECONDS = 60
FRAME_JOB_TIMEOUT_SECONDS = 3600
FRAME_URL_SECONDS = 300
MAX_CONSECUTIVE_FAILURES = 3
QUEUE_DEDUP_SECONDS = 30


class CategoryCoverError(Exception):
    """No se pudieron extraer los fotogramas. Los mensajes se pueden mostrar al equipo."""


# ---------------------------------------------------------------------------
# Correspondencia entre categorías y marcadores
# ---------------------------------------------------------------------------

def category_aliases(raw):
    """Separa los alias escritos en Studio, sin vacíos ni duplicados."""
    aliases, seen = [], set()
    for part in (raw or "").split(","):
        alias = " ".join(part.split())
        key = nombre_normalizado(alias)
        if key and key not in seen:
            seen.add(key)
            aliases.append(alias)
    return aliases


def marker_keys(category):
    """Claves normalizadas de los títulos de marcador que ilustran la categoría."""
    keys = {nombre_normalizado(category.nombre)}
    keys.update(nombre_normalizado(alias) for alias in category_aliases(category.alias_marcadores))
    keys.discard("")
    return keys


def approved_marker_titles():
    """Títulos de marcadores aprobados, del más usado al menos usado, para sugerir alias."""
    from django.db.models import Count

    rows = (
        MarcadorVideo.objects.filter(estado=EstadoRevision.APROBADO)
        .values("titulo")
        .annotate(total=Count("pk"))
        .order_by("-total", "titulo")
    )
    return [(row["titulo"], row["total"]) for row in rows]


# ---------------------------------------------------------------------------
# Extracción de fotogramas
# ---------------------------------------------------------------------------

def marker_frame_seconds(start, end, duration):
    """Segundos de los fotogramas de un marcador: tres puntos repartidos en su tramo."""
    if duration is not None and start >= duration:
        return []
    if end is None or end <= start:
        end = start + OPEN_MARKER_SECONDS
    if duration is not None:
        end = min(end, max(duration - 1, start))
    seconds = []
    for position in FRAME_POSITIONS:
        second = int(start + (end - start) * position)
        if all(abs(second - previous) >= MIN_FRAME_GAP_SECONDS for previous in seconds):
            seconds.append(second)
    return seconds


def low_priority_prefix():
    """Baja la prioridad de CPU y disco de FFmpeg para que la web siempre tenga recursos."""
    prefix = []
    if shutil.which("nice"):
        prefix += ["nice", "-n", "19"]
    if shutil.which("ionice"):
        prefix += ["ionice", "-c", "3", "-t"]
    return prefix


def frame_command(source, second, output_path, *, remote=False):
    """FFmpeg de un solo hilo que busca el segundo indicado y escribe un PNG."""
    return [
        *low_priority_prefix(),
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        *mp4_input_options(remote=remote), "-threads", "1", "-ss", str(second), "-i", str(source),
        "-map", "0:v:0", "-frames:v", "1", "-an", "-sn", "-dn",
        "-filter_threads", "1", "-vf", f"scale=-2:{FRAME_HEIGHT}", "-threads", "1",
        "-f", "image2", "-c:v", "png", str(output_path),
    ]


def extract_frames(get_source, seconds, *, remote=False):
    """Extrae los fotogramas de uno en uno y entrega (segundo, bytes WebP) apenas cada uno está listo.

    `get_source` devuelve la ruta o una URL firmada recién creada, para que no venza en videos largos.
    Un fotograma que falla se omite y queda pendiente para la próxima ejecución.
    """
    failures = successes = 0
    with TemporaryDirectory(prefix="soplax-portadas-") as directory:
        for second in seconds:
            if failures >= MAX_CONSECUTIVE_FAILURES and not successes:
                raise CategoryCoverError("No se pudieron extraer los fotogramas del MP4.")
            path = Path(directory) / f"{second}.png"
            try:
                subprocess.run(
                    frame_command(get_source(), second, path, remote=remote),
                    check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=FRAME_TIMEOUT_SECONDS,
                )
                content = thumbnail_webp_content(path.read_bytes())
            except FileNotFoundError:
                raise CategoryCoverError("ffmpeg no está disponible para extraer fotogramas.") from None
            except (OSError, ValueError, subprocess.SubprocessError):
                # La salida de FFmpeg puede incluir la URL firmada de S3. Solo se informa un mensaje fijo.
                failures += 1
                logger.warning("No se pudo extraer el fotograma del segundo %s.", second)
                continue
            finally:
                path.unlink(missing_ok=True)
            failures = 0
            successes += 1
            yield second, content


def discard_cover_file(name):
    if not name:
        return
    try:
        PortadaCategoria._meta.get_field("imagen").storage.delete(name)
    except Exception:
        logger.exception("No se pudo eliminar el fotograma %s.", name)


def _store_frame(cover, content, video_key, using):
    """Guarda la imagen y actualiza la fila. Devuelve False si la fila ya no existe."""
    field = PortadaCategoria._meta.get_field("imagen")
    previous = cover.imagen.name if cover.imagen else ""
    name = field.generate_filename(cover, "portada.webp")
    try:
        stored = field.storage.save(name, ContentFile(content), max_length=field.max_length)
    except (BotoCoreError, ClientError, OSError):
        logger.exception("No se pudo guardar el fotograma del video %s.", cover.video_id)
        raise CategoryCoverError("No se pudo guardar el fotograma.") from None
    try:
        updated = PortadaCategoria.objects.using(using).filter(pk=cover.pk).update(
            imagen=stored, archivo_video=video_key,
        )
    except DatabaseError:
        discard_cover_file(stored)
        raise
    if not updated:
        discard_cover_file(stored)
        return False
    if previous and previous != stored:
        discard_cover_file(previous)
    return True


def generate_video_cover_frames(video_id):
    """Crea los fotogramas pendientes del video: marcadores aprobados y portadas elegidas en Studio.

    Es idempotente: solo extrae lo que falta o lo que quedó de un archivo de video anterior.
    Devuelve la cantidad de fotogramas guardados.
    """
    using = router.db_for_write(PortadaCategoria)
    current = (
        Videos.objects.using(using).filter(pk=video_id).exclude(video="")
        .values("video", "duracion_segundos").first()
    )
    if current is None:
        return 0
    video_key, duration = current["video"], current["duracion_segundos"]
    covers = PortadaCategoria.objects.using(using)

    markers = list(
        MarcadorVideo.objects.using(using)
        .filter(video_id=video_id, estado=EstadoRevision.APROBADO, archivo_validado=video_key)
        .values_list("pk", "inicio", "fin")
    )
    existing = {
        (cover.marcador_id, cover.segundo): cover
        for cover in covers.filter(video_id=video_id, origen=PortadaCategoria.Origen.MARCADOR)
    }
    for marker_id, start, end in markers:
        for second in marker_frame_seconds(start, end, duration):
            if (marker_id, second) in existing:
                continue
            try:
                with transaction.atomic(using=using):
                    existing[(marker_id, second)] = covers.create(
                        origen=PortadaCategoria.Origen.MARCADOR, video_id=video_id, marcador_id=marker_id, segundo=second,
                    )
            except IntegrityError:
                # Otro trabajo creó la misma fila al mismo tiempo; se completa con la existente.
                existing[(marker_id, second)] = covers.get(marcador_id=marker_id, segundo=second)

    pending = list(
        covers.filter(video_id=video_id, descartada=False).exclude(origen=PortadaCategoria.Origen.MINIATURA)
        .filter(Q(imagen="") | ~Q(archivo_video=video_key))
    )
    if not pending:
        return 0
    storage = Videos._meta.get_field("video").storage

    def get_source():
        try:
            return stored_video_source(storage, video_key, expire=FRAME_URL_SECONDS)[0]
        except VideoDurationError as error:
            raise CategoryCoverError(str(error)) from None

    try:
        remote = stored_video_source(storage, video_key, expire=FRAME_URL_SECONDS)[1]
    except VideoDurationError as error:
        raise CategoryCoverError(str(error)) from None
    by_second = {}
    for cover in pending:
        if duration is None or cover.segundo < duration:
            by_second.setdefault(cover.segundo, []).append(cover)
    saved = 0
    # Cada fotograma se guarda apenas se extrae: una interrupción no pierde el trabajo hecho.
    for second, content in extract_frames(get_source, sorted(by_second), remote=remote):
        for cover in by_second[second]:
            if _store_frame(cover, content, video_key, using):
                saved += 1
    return saved


def video_cover_plan(video_id):
    """Plan de solo lectura: (fotogramas nuevos de marcadores, fotogramas pendientes o desactualizados)."""
    current = Videos.objects.filter(pk=video_id).exclude(video="").values("video", "duracion_segundos").first()
    if current is None:
        return 0, 0
    video_key, duration = current["video"], current["duracion_segundos"]
    existing = set(
        PortadaCategoria.objects.filter(video_id=video_id, origen=PortadaCategoria.Origen.MARCADOR)
        .values_list("marcador_id", "segundo")
    )
    markers = MarcadorVideo.objects.filter(
        video_id=video_id, estado=EstadoRevision.APROBADO, archivo_validado=video_key,
    ).values_list("pk", "inicio", "fin")
    new = sum(
        1
        for marker_id, start, end in markers
        for second in marker_frame_seconds(start, end, duration)
        if (marker_id, second) not in existing
    )
    pending = (
        PortadaCategoria.objects.filter(video_id=video_id, descartada=False).exclude(origen=PortadaCategoria.Origen.MINIATURA)
        .filter(Q(imagen="") | ~Q(archivo_video=video_key)).count()
    )
    return new, pending


def videos_needing_covers():
    """Videos con archivo que tienen marcadores aprobados o portadas por generar."""
    with_markers = MarcadorVideo.objects.filter(
        estado=EstadoRevision.APROBADO, archivo_validado=F("video__video"),
    ).values("video_id")
    with_pending = PortadaCategoria.objects.filter(descartada=False).exclude(origen=PortadaCategoria.Origen.MINIATURA).filter(
        Q(imagen="") | ~Q(archivo_video=F("video__video"))
    ).values("video_id")
    return (
        Videos.objects.exclude(video="").filter(Q(pk__in=with_markers) | Q(pk__in=with_pending))
        .order_by("pk").values_list("pk", flat=True)
    )


def _run_or_enqueue(video_id):
    try:
        if settings.DEVELOPMENT:
            generate_video_cover_frames(video_id)
            return
        try:
            if not cache.add(f"portadas-categorias:cola:{video_id}", 1, QUEUE_DEDUP_SECONDS):
                return
        except Exception:
            logger.warning("No se pudo comprobar la cola de portadas del video %s.", video_id)
        import django_rq

        django_rq.get_queue(PREVIEW_QUEUE, commit_mode="auto").enqueue(
            generate_video_cover_frames,
            video_id,
            description=f"Portadas de categorías del video {video_id}",
            job_timeout=FRAME_JOB_TIMEOUT_SECONDS,
            result_ttl=0,
            failure_ttl=7 * 24 * 3600,
        )
    except CategoryCoverError as error:
        logger.warning("No se pudieron crear las portadas del video %s: %s", video_id, error)
    except Exception:
        logger.exception("No se pudieron programar las portadas del video %s.", video_id)


def queue_video_cover_frames(video_id, *, using=None):
    """Programa los fotogramas del video cuando se confirme la transacción en curso."""
    transaction.on_commit(lambda: _run_or_enqueue(video_id), using=using)


def marker_saved(sender, instance, raw=False, using=None, **kwargs):
    # En desarrollo se generan con el comando; así las pruebas y cargas locales no lanzan FFmpeg.
    if raw or settings.DEVELOPMENT or instance.estado != EstadoRevision.APROBADO:
        return
    queue_video_cover_frames(instance.video_id, using=using)


def cover_deleted(sender, instance, using=None, **kwargs):
    name = instance.imagen.name if instance.imagen else ""
    if name:
        transaction.on_commit(lambda: discard_cover_file(name), using=using)


def connect():
    from django.db.models.signals import post_delete, post_save

    post_save.connect(marker_saved, sender=MarcadorVideo, dispatch_uid="portadas_marcador_guardado")
    post_delete.connect(cover_deleted, sender=PortadaCategoria, dispatch_uid="portadas_fotograma_eliminado")


# ---------------------------------------------------------------------------
# Selección para el directorio público
# ---------------------------------------------------------------------------

def _usable_covers():
    public_ids = Videos.objects.publicos().exclude(video="").values("pk")
    return (
        PortadaCategoria.objects.filter(descartada=False, video_id__in=public_ids)
        .exclude(imagen="")
        .filter(Q(archivo_video=F("video__video")) | Q(origen=PortadaCategoria.Origen.MINIATURA))
    )


def category_cover_entries(categories):
    """Portadas utilizables por categoría: {id: [(nombre de imagen, verificada), ...]}."""
    keys = {category.pk: marker_keys(category) for category in categories}
    entries = {category.pk: [] for category in categories}
    usable = _usable_covers()
    picked = (
        usable.filter(origen__in=[PortadaCategoria.Origen.MANUAL, PortadaCategoria.Origen.MINIATURA], categoria_id__in=list(entries))
        .order_by("pk").values_list("categoria_id", "imagen", "verificada")
    )
    for category_id, image, verified in picked:
        entries[category_id].append((image, verified))
    by_key = {}
    from_markers = (
        usable.filter(origen=PortadaCategoria.Origen.MARCADOR, marcador__estado=EstadoRevision.APROBADO)
        .order_by("pk").values_list("marcador__titulo", "imagen", "verificada")
    )
    for title, image, verified in from_markers:
        by_key.setdefault(nombre_normalizado(title), []).append((image, verified))
    for category_id, category_keys in keys.items():
        for key in sorted(category_keys):
            entries[category_id].extend(by_key.get(key, ()))
    return {category_id: list(dict.fromkeys(items)) for category_id, items in entries.items() if items}


def cover_pools(categories):
    """Imágenes candidatas por categoría: solo las verificadas si hay alguna; si no, las automáticas."""
    pools = {}
    for category_id, items in category_cover_entries(categories).items():
        verified = [image for image, is_verified in items if is_verified]
        pools[category_id] = list(dict.fromkeys(verified or [image for image, _ in items]))
    return pools


def category_cover_status(categories):
    """Estado de portada por categoría: {id: (verificadas, por verificar)}. Sin entrada: sin portada."""
    return {
        category_id: (
            sum(1 for _, verified in items if verified),
            sum(1 for _, verified in items if not verified),
        )
        for category_id, items in category_cover_entries(categories).items()
    }


def thumbnail_pools(category_ids):
    """Miniaturas de videos públicos por categoría, como respaldo: {id: [nombre de imagen, ...]}."""
    public_ids = Videos.objects.publicos().exclude(video="").exclude(miniatura="").values("pk")
    rows = (
        Videos.categorias.through.objects.filter(categoria_id__in=category_ids, videos_id__in=public_ids)
        .order_by("categoria_id", "videos_id")
        .values_list("categoria_id", "videos__miniatura")
    )
    pools = {}
    for category_id, image in rows:
        pools.setdefault(category_id, []).append(image)
    return pools


def _assign(pools, day, used):
    chosen = {}
    # Las categorías con menos opciones eligen primero para que las grandes absorban las coincidencias.
    for category_id in sorted(pools, key=lambda pk: (len(pools[pk]), pk)):
        pool = pools[category_id]
        start = random.Random(f"{day}:{category_id}").randrange(len(pool))
        rotated = pool[start:] + pool[:start]
        pick = next((image for image in rotated if image not in used), rotated[0])
        used.add(pick)
        chosen[category_id] = pick
    return chosen


def category_cover_urls(categories):
    """Una portada por categoría que rota cada día sin repetir imagen en la página: {id: url}."""
    categories = list(categories)
    if not categories:
        return {}
    day = timezone.localdate().isoformat()
    frames = cover_pools(categories)
    fallback = thumbnail_pools([category.pk for category in categories if category.pk not in frames])
    used = set()
    frame_picks = _assign(frames, day, used)
    thumbnail_picks = _assign(fallback, day, used)
    frame_storage = PortadaCategoria._meta.get_field("imagen").storage
    thumbnail_storage = Videos._meta.get_field("miniatura").storage
    urls = {category_id: frame_storage.url(name) for category_id, name in frame_picks.items()}
    urls.update({category_id: thumbnail_storage.url(name) for category_id, name in thumbnail_picks.items()})
    return urls


# ---------------------------------------------------------------------------
# Studio
# ---------------------------------------------------------------------------

STUDIO_COVER_LIMIT = 120


def studio_category_covers(category):
    """Portadas de la categoría para revisarlas en Studio, incluidas las descartadas y pendientes."""
    keys = marker_keys(category)
    titles = [
        title for title in
        MarcadorVideo.objects.filter(estado=EstadoRevision.APROBADO).values_list("titulo", flat=True).distinct()
        if nombre_normalizado(title) in keys
    ]
    covers = (
        PortadaCategoria.objects.filter(
            Q(origen__in=[PortadaCategoria.Origen.MANUAL, PortadaCategoria.Origen.MINIATURA], categoria=category)
            | Q(origen=PortadaCategoria.Origen.MARCADOR, marcador__titulo__in=titles,
                marcador__estado=EstadoRevision.APROBADO)
        )
        .select_related("video", "marcador")
        .order_by("descartada", "origen", "video__nombre", "segundo")[:STUDIO_COVER_LIMIT]
    )
    return list(covers)


def copy_video_thumbnail(cover):
    """Copia la miniatura del video como imagen propia de la portada, en WebP."""
    thumbnail = Videos._meta.get_field("miniatura").storage
    field = PortadaCategoria._meta.get_field("imagen")
    name = cover.video.miniatura.name
    if not name:
        raise CategoryCoverError("El video no tiene miniatura.")
    try:
        with thumbnail.open(name, "rb") as source:
            content = thumbnail_webp_content(source.read())
        stored = field.storage.save(field.generate_filename(cover, "portada.webp"), ContentFile(content),
                                    max_length=field.max_length)
    except (BotoCoreError, ClientError, OSError, ValueError):
        logger.exception("No se pudo copiar la miniatura del video %s.", cover.video_id)
        raise CategoryCoverError("No se pudo copiar la miniatura del video.") from None
    cover.imagen = stored
    return stored


SUGGESTION_LIMIT = 40


def marker_moments(category):
    """Momentos sugeridos de los videos de la categoría: primero los marcadores que coinciden con ella."""
    keys = marker_keys(category)
    rows = (
        MarcadorVideo.objects.filter(
            video__categorias=category, estado=EstadoRevision.APROBADO, archivo_validado=F("video__video"),
        )
        .exclude(video__video="")
        .order_by("video__nombre", "inicio")
        .values_list("video_id", "video__nombre", "titulo", "inicio", "fin", "video__duracion_segundos")
    )
    moments = []
    for video_id, video_name, title, start, end, duration in rows:
        seconds = marker_frame_seconds(start, end, duration)
        if not seconds:
            continue
        second = seconds[len(seconds) // 2]
        moments.append({
            "video": video_id, "video_nombre": video_name, "titulo": title, "segundo": second,
            "momento": f"{second // 60}:{second % 60:02d}", "coincide": nombre_normalizado(title) in keys,
        })
    moments.sort(key=lambda item: not item["coincide"])
    return moments[:SUGGESTION_LIMIT]


def _words(text):
    return {
        word for word in ("".join(c if c.isalnum() else " " for c in text.casefold())).split()
        if len(word) >= 3
    }


def alias_candidates(category, titles):
    """Títulos de marcadores parecidos a la categoría que todavía no la ilustran."""
    keys = marker_keys(category)
    words = {nombre_normalizado(word) for word in _words(category.nombre)}
    candidates = []
    for title, _total in titles:
        key = nombre_normalizado(title)
        if key in keys:
            continue
        title_words = {nombre_normalizado(word) for word in _words(title)}
        if words & title_words or any(word and word in key for word in words if len(word) >= 4):
            candidates.append(title)
    return candidates[:12]
