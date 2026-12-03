from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from app.models import SEOChangeLog, Usuario


class Command(BaseCommand):
    help = "Retención del historial SEO. Solo lectura por defecto; elimina un lote acotado únicamente con --aplicar."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=365)
        parser.add_argument("--limit", type=int, default=1000)
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--aplicar", action="store_true")
        parser.add_argument("--usuario", type=int)

    def handle(self, *args, **options):
        if not 30 <= options["days"] <= 3650 or not 1 <= options["limit"] <= 5000:
            raise CommandError("Usa entre 30 y 3650 días y entre 1 y 5000 registros por lote.")
        if options["dry_run"] and options["aplicar"]:
            raise CommandError("Elige --dry-run o --aplicar.")
        if options["aplicar"] and not Usuario.objects.filter(pk=options["usuario"], is_active=True, is_staff=True, is_superuser=True).exists():
            raise CommandError("Para aplicar, indica --usuario con un superusuario activo de SoplaX.")
        cutoff = timezone.now() - timedelta(days=options["days"])
        candidates = SEOChangeLog.objects.filter(created_at__lt=cutoff).order_by("pk")
        ids = list(candidates.values_list("pk", flat=True)[:options["limit"]])
        self.stdout.write(f"Registros anteriores al límite: {candidates.count()}. Lote: {len(ids)}. IDs: {ids}.")
        if not options["aplicar"]:
            self.stdout.write("DRY RUN: no se modificaron datos ni se generaron auditorías o notificaciones.")
            return
        with transaction.atomic():
            locked = list(SEOChangeLog.objects.select_for_update().filter(pk__in=ids, created_at__lt=cutoff).values_list("pk", flat=True))
            SEOChangeLog.objects.filter(pk__in=locked).delete()
        self.stdout.write(f"Eliminados: {len(locked)}. Los metadatos activos no se modificaron.")
