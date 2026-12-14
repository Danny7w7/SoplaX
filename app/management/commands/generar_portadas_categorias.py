from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from app.category_covers import (
    CategoryCoverError, generate_video_cover_frames, video_cover_plan, videos_needing_covers,
)


def positive_int(value):
    number = int(value)
    if number < 1:
        raise ValueError
    return number


class Command(BaseCommand):
    help = (
        "Extrae los fotogramas de marcadores aprobados y de portadas elegidas en Studio para el directorio "
        "de categorías. Simula por defecto."
    )

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Muestra el plan de solo lectura.")
        mode.add_argument("--aplicar", action="store_true", help="Extrae y guarda los fotogramas.")
        parser.add_argument("--video", type=positive_int, help="Procesa solo este video.")
        parser.add_argument("--limite", type=positive_int, help="Procesa como máximo esta cantidad de videos.")

    def handle(self, *args, **options):
        apply = options["aplicar"]
        try:
            candidates = [options["video"]] if options["video"] else list(videos_needing_covers())
        except DatabaseError as error:
            raise CommandError("Comprueba la conexión y las migraciones del catálogo de SoplaX.") from error
        if options["limite"]:
            candidates = candidates[: options["limite"]]

        try:
            self.process(candidates, apply)
        except KeyboardInterrupt:
            # Sin traceback: el de FFmpeg incluiría la URL firmada del video.
            raise CommandError(
                "Interrumpido. Los fotogramas ya guardados se conservan; vuelve a ejecutar para completar el resto."
            ) from None

    def process(self, candidates, apply):
        planned = saved = 0
        failures = []
        for video_id in candidates:
            try:
                new, pending = video_cover_plan(video_id)
                total = new + pending
                if not total:
                    continue
                planned += total
                if apply:
                    count = generate_video_cover_frames(video_id)
                    saved += count
                    note = "" if count >= total else " Los faltantes quedan pendientes para la próxima ejecución."
                    self.stdout.write(f"Video {video_id}: {count} fotogramas guardados de {total} planeados.{note}")
                else:
                    self.stdout.write(f"Video {video_id}: {new} fotogramas nuevos y {pending} por regenerar.")
            except (CategoryCoverError, DatabaseError) as error:
                failures.append(video_id)
                self.stderr.write(f"Video {video_id}: {error}")

        if apply:
            result = f"Aplicado: {saved} fotogramas guardados de {planned} planeados"
        else:
            result = f"Simulación: {planned} fotogramas por extraer"
        self.stdout.write(f"{result}. Videos revisados: {len(candidates)}. Errores: {len(failures)}.")
        if failures:
            raise CommandError("Algunos videos fallaron. Revisa los errores y repite la simulación.")
