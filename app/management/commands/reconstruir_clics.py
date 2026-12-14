from datetime import datetime, timezone as dt_timezone
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import F, Sum

from app.models import IntentoReproduccion, ReproduccionesDiarias, Videos


# Comprobante permanente que impide sumar dos veces las mismas reproducciones.
CENTINELA = UUID("b0c4d1f2-7e3a-4c55-8d29-61f0a9e3c7b8")
CENTINELA_VENCE = datetime(9999, 12, 31, tzinfo=dt_timezone.utc)


class Command(BaseCommand):
    help = (
        "Pone al día el contador de clics (Videos.visitas), congelado desde la medición de reproducciones "
        "válidas: le suma las reproducciones válidas registradas, porque cada una implica al menos una "
        "apertura de la página. Se aplica una sola vez."
    )

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Muestra los cambios sin escribir (por defecto).")
        mode.add_argument("--aplicar", action="store_true", help="Escribe los nuevos contadores.")

    def handle(self, *args, **options):
        aplicar = options["aplicar"]
        if IntentoReproduccion.objects.filter(pk=CENTINELA).exists():
            message = "La reconstrucción de clics ya se aplicó; no se vuelve a sumar."
            if aplicar:
                raise CommandError(message)
            self.stdout.write(message)
            return

        with transaction.atomic():
            plays = dict(
                ReproduccionesDiarias.objects.order_by().values("video_id")
                .annotate(validas=Sum("total")).filter(validas__gt=0).values_list("video_id", "validas")
            )
            videos = Videos.objects.filter(pk__in=plays).order_by("pk")
            if aplicar:
                videos = videos.select_for_update()
            rows = list(videos.values_list("pk", "nombre", "visitas"))

            self.stdout.write(f"{'ID':>6}  {'Actual':>10}  {'Nuevo':>10}  {'Suma':>8}  Video")
            for pk, nombre, visitas in rows:
                suma = plays[pk]
                self.stdout.write(f"{pk:>6}  {visitas:>10}  {visitas + suma:>10}  {'+' + str(suma):>8}  {nombre[:60]}")
            total = sum(plays[pk] for pk, _, _ in rows)

            if not aplicar:
                self.stdout.write(
                    f"Simulación: {len(rows)} video(s) recibirían {total} clic(s) en total. "
                    "Ejecuta con --aplicar una sola vez, justo después de desplegar el contador de clics."
                )
                return

            for pk, _, _ in rows:
                Videos.objects.filter(pk=pk).update(visitas=F("visitas") + plays[pk])
            IntentoReproduccion.objects.create(pk=CENTINELA, vence=CENTINELA_VENCE)

        self.stdout.write(self.style.SUCCESS(f"Aplicado: {len(rows)} video(s) actualizados, {total} clic(s) sumados."))
