from pathlib import Path
from tempfile import TemporaryDirectory

from botocore.exceptions import BotoCoreError, ClientError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, router

from app.models import Videos
from app.video_previews import VideoPreviewError, generate_video_preview, preview_problems
from app.video_timeline import VideoTimelineError, read_stored_timeline


def positive_int(value):
    number = int(value)
    if number < 1:
        raise ValueError
    return number


class Command(BaseCommand):
    help = (
        "Revisa las vistas previas del catálogo de SoplaX y rehace las dañadas (congeladas o con otra "
        "duración). Informa los MP4 originales con huecos. Simula por defecto."
    )

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Solo revisa e informa.")
        mode.add_argument(
            "--aplicar", action="store_true",
            help="Rehace las vistas previas dañadas. La anterior se borra solo si la nueva pasa la revisión.",
        )
        parser.add_argument("--video", type=positive_int, action="append", help="Revisa solo este ID (repetible).")
        parser.add_argument("--limite", type=positive_int, help="Revisa como máximo esta cantidad de videos.")

    def handle(self, *args, **options):
        apply = options["aplicar"]
        using = router.db_for_write(Videos)
        videos = Videos.objects.using(using).exclude(video="").exclude(preview="").order_by("pk")
        if options["video"]:
            videos = videos.filter(pk__in=options["video"])
        try:
            rows = videos.values_list("pk", "video", "preview", "duracion_segundos")
            candidates = list(rows[: options["limite"]] if options["limite"] else rows)
        except DatabaseError as error:
            raise CommandError("Comprueba la conexión y las migraciones del catálogo de SoplaX.") from error

        video_storage = Videos._meta.get_field("video").storage
        preview_storage = Videos._meta.get_field("preview").storage
        healthy = damaged = repaired = skipped = 0
        failures = []
        damaged_sources = []

        for video_id, key, preview, duration in candidates:
            try:
                timeline = read_stored_timeline(video_storage, key)
            except VideoTimelineError as error:
                failures.append(video_id)
                self.stderr.write(f"Video {video_id}: {error}")
                continue
            # Un segmento perdido deja un hueco en la imagen y otro en el audio: se cuenta una vez.
            gaps = timeline.video.gaps
            if gaps:
                damaged_sources.append(video_id)
                sample = ", ".join(f"{self.clock(start)} (+{length:g} s)" for start, length in gaps[:4])
                more = f" y {len(gaps) - 4} más" if len(gaps) > 4 else ""
                self.stdout.write(
                    f"Video {video_id}: el MP4 original tiene {len(gaps)} tramos de imagen congelada: {sample}{more}. "
                    "Revísalo con reparar_huecos_videos."
                )

            try:
                problems = self.check_preview(preview_storage, preview, duration or timeline.video.duration)
            except (BotoCoreError, ClientError, OSError, VideoPreviewError) as error:
                failures.append(video_id)
                self.stderr.write(f"Video {video_id}: no se pudo revisar la vista previa: {error}")
                continue
            if not problems:
                healthy += 1
                continue

            damaged += 1
            reason = "; ".join(problems)
            if not apply:
                self.stdout.write(f"Video {video_id}: vista previa dañada ({reason}); se rehará.")
                continue
            try:
                name = generate_video_preview(video_id, key)
            except (VideoPreviewError, DatabaseError) as error:
                failures.append(video_id)
                self.stderr.write(f"Video {video_id}: se conserva la vista previa anterior ({reason}). {error}")
                continue
            if name is None:
                skipped += 1
                self.stdout.write(f"Video {video_id}: cambió durante el proceso; se omitió.")
                continue
            repaired += 1
            self.stdout.write(f"Video {video_id}: vista previa rehecha ({reason}) → {name}.")

        if apply:
            result = f"Aplicado: {repaired} vistas previas rehechas. Omitidas por cambios: {skipped}"
        else:
            result = f"Simulación: {damaged} vistas previas por rehacer"
        self.stdout.write(
            f"{result}. Revisadas: {len(candidates)}. Sanas: {healthy}. Dañadas: {damaged}. "
            f"MP4 originales con huecos: {len(damaged_sources)}. Errores: {len(failures)}."
        )
        if damaged_sources:
            self.stdout.write(
                "IDs con huecos (reparar_huecos_videos los convierte en saltos): "
                + ", ".join(map(str, damaged_sources)) + "."
            )
        if failures:
            raise CommandError("Algunos videos fallaron. Revisa los errores y repite la simulación.")

    @staticmethod
    def check_preview(storage, name, duration):
        with TemporaryDirectory(prefix="soplax-preview-check-") as directory:
            path = Path(directory) / "preview.mp4"
            with storage.open(name, "rb") as source, path.open("wb") as target:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    target.write(chunk)
            return preview_problems(path, duration)

    @staticmethod
    def clock(seconds):
        minutes, seconds = divmod(int(seconds), 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"
