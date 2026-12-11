from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection, transaction

from app.models import IndiceBusqueda, Videos
from app.search_index import reindexar


class Command(BaseCommand):
    help = "Reconstruye el índice del buscador público de SoplaX. Simula por defecto."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Muestra cuántos videos se indexarían.")
        mode.add_argument("--aplicar", action="store_true", help="Reconstruye el índice de todos los videos.")

    def handle(self, *args, **options):
        try:
            total = Videos.objects.count()
            indexados = IndiceBusqueda.objects.count()
            faltantes = Videos.objects.filter(indice_busqueda__isnull=True).count()
        except DatabaseError as error:
            raise CommandError("Comprueba la conexión y aplica las migraciones del buscador.") from error

        motor = "PostgreSQL: texto completo y trigramas" if connection.vendor == "postgresql" else (
            f"{connection.vendor}: búsqueda alterna sin tsvector"
        )
        self.stdout.write(f"Motor: {motor}.")
        if not options["aplicar"]:
            self.stdout.write(
                f"Simulación: {total} videos por indexar. Filas actuales: {indexados}. "
                f"Videos sin fila: {faltantes}. Altas: 0. Cambios: 0. Bajas: 0."
            )
            return

        ids = list(Videos.objects.order_by("pk").values_list("pk", flat=True))
        try:
            with transaction.atomic():
                escritas = reindexar(ids)
        except DatabaseError as error:
            raise CommandError("Un error de base de datos revirtió la reconstrucción del índice.") from error
        self.stdout.write(
            f"Aplicado: {escritas} filas reconstruidas de {total} videos. "
            f"Altas: {max(escritas - indexados, 0)}. Cambios: {min(indexados, escritas)}. Bajas: 0."
        )
