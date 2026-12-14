from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, router, transaction

from app.models import Videos
from app.verticales import VERTICAL_NOMBRE, categoria_vertical, marcar_vertical
from app.video_durations import VideoDurationError, read_stored_video_probe


class Command(BaseCommand):
    help = (
        "Lee con ffprobe la orientación de los MP4 guardados y agrega la categoría «Vertical» "
        "a los que se reproducen más altos que anchos. Simula por defecto."
    )

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Muestra el plan de solo lectura.")
        mode.add_argument("--aplicar", action="store_true", help="Agrega la categoría a los videos verticales.")
        parser.add_argument("--video", type=int, action="append", dest="ids", metavar="ID",
                            help="Revisa solo este video. Se puede repetir.")

    def handle(self, *args, **options):
        apply = options["aplicar"]
        using = router.db_for_write(Videos)
        videos = Videos.objects.using(using).exclude(video="")
        if options["ids"]:
            videos = videos.filter(pk__in=options["ids"])
        try:
            categoria = categoria_vertical(using=using)
            if categoria is not None:
                videos = videos.exclude(categorias=categoria)
            candidates = list(videos.order_by("pk").values_list("pk", "video"))
        except DatabaseError as error:
            raise CommandError("Comprueba la conexión y las migraciones del catálogo de SoplaX.") from error

        storage = Videos._meta.get_field("video").storage
        verticals, failures = [], []
        for video_id, key in candidates:
            try:
                probe = read_stored_video_probe(storage, key)
            except VideoDurationError as error:
                failures.append(video_id)
                self.stderr.write(f"Video {video_id}: {error}")
                continue
            if probe.vertical:
                verticals.append(video_id)
                self.stdout.write(f"Video {video_id}: vertical → categoría «{VERTICAL_NOMBRE}».")

        if apply and verticals:
            try:
                with transaction.atomic(using=using):
                    for video in Videos.objects.using(using).filter(pk__in=verticals):
                        marcar_vertical(video, using=using)
            except DatabaseError as error:
                raise CommandError("Un error de base de datos revirtió el lote de videos verticales.") from error

        result = "Aplicado" if apply else "Simulación"
        self.stdout.write(
            f"{result}: {len(verticals)} videos verticales de {len(candidates)} revisados. "
            f"Errores de lectura: {len(failures)}."
            + ("" if categoria or not verticals else f" Se {'creó' if apply else 'creará'} la categoría «{VERTICAL_NOMBRE}».")
        )
