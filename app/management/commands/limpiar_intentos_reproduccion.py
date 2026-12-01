from django.core.management.base import BaseCommand
from django.utils import timezone

from app.models import IntentoReproduccion


class Command(BaseCommand):
    help = "Elimina comprobantes de reproducción vencidos del PostgreSQL de SoplaX."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Muestra los comprobantes vencidos (por defecto).")
        mode.add_argument("--aplicar", action="store_true", help="Elimina los comprobantes vencidos.")

    def handle(self, *args, **options):
        vencidos = IntentoReproduccion.objects.filter(vence__lt=timezone.now())
        if not options["aplicar"]:
            self.stdout.write(f"Simulación: {vencidos.count()} comprobantes vencidos por eliminar.")
            return
        total = 0
        while ids := list(vencidos.order_by("vence", "pk").values_list("pk", flat=True)[:5000]):
            eliminados, _ = vencidos.filter(pk__in=ids).delete()
            total += eliminados
        self.stdout.write(self.style.SUCCESS(f"Aplicado: {total} comprobantes vencidos eliminados."))
