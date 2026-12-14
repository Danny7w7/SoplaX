from time import sleep

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, router
from django.db.models import Q
from django.forms import ValidationError

from app.management.commands.copiar_retratos_theporndb import copy_portrait
from app.models import EstadoRevision, Estudio, RecursoMetadato
from app.theporndb import PROVEEDOR, ThePornDBError


def studios_without_logo(using, studio_ids=None):
    """Estudios vigentes sin un logo propio aprobado."""
    published = RecursoMetadato.objects.using(using).filter(
        tipo=RecursoMetadato.Tipo.LOGO, estado=EstadoRevision.APROBADO, estudio__isnull=False,
    ).exclude(archivo="").exclude(autorizacion="").values("estudio_id")
    studios = (
        Estudio.objects.using(using)
        .exclude(estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO))
        .exclude(pk__in=published)
    )
    if studio_ids:
        studios = studios.filter(pk__in=studio_ids)
    return studios.order_by("pk")


def logo_candidates(studio, using):
    """Logos de ThePornDB aún sin copiar."""
    return list(
        RecursoMetadato.objects.using(using)
        .select_related("referencia")
        .filter(estudio=studio, tipo=RecursoMetadato.Tipo.LOGO, archivo="")
        .exclude(url_origen="")
        .exclude(estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO))
        .filter(Q(referencia__isnull=True) | Q(referencia__proveedor=PROVEEDOR))
        .order_by("orden", "pk")
    )


class Command(BaseCommand):
    help = (
        "Copia al almacenamiento de SoplaX el logo de ThePornDB de los estudios que aún no tienen uno "
        "y lo aprueba. Simula por defecto."
    )

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Muestra el plan de solo lectura.")
        mode.add_argument("--aplicar", action="store_true", help="Descarga, guarda y aprueba los logos.")
        parser.add_argument("--estudio", type=int, action="append", help="Limita la copia a este ID (repetible).")
        parser.add_argument("--limite", type=int, default=0, help="Máximo de estudios a procesar (0 = sin límite).")
        parser.add_argument("--pausa", type=float, default=0.5, help="Segundos entre descargas al CDN.")

    def handle(self, *args, **options):
        apply = options["aplicar"]
        if options["limite"] < 0 or options["pausa"] < 0:
            raise CommandError("--limite y --pausa no admiten valores negativos.")
        using = router.db_for_write(RecursoMetadato)
        try:
            studios = list(studios_without_logo(using, options["estudio"]))
            plan = [(studio, logo_candidates(studio, using)) for studio in studios]
        except DatabaseError as error:
            raise CommandError("Comprueba la conexión y las migraciones del catálogo de SoplaX.") from error

        pending = [(studio, candidates) for studio, candidates in plan if candidates]
        without_source = len(plan) - len(pending)
        if options["limite"]:
            pending = pending[: options["limite"]]

        copied, failures = 0, 0
        for index, (studio, candidates) in enumerate(pending):
            if not apply:
                self.stdout.write(f"Estudio {studio.pk} «{studio.nombre}»: copiaría {candidates[0].url_origen}")
                continue
            if index and options["pausa"]:
                sleep(options["pausa"])
            errors = []
            for resource in candidates:
                try:
                    copy_portrait(resource, using=using)
                except (ThePornDBError, ValidationError, CommandError, OSError) as error:
                    message = "; ".join(error.messages) if isinstance(error, ValidationError) else str(error)
                    errors.append(message)
                    continue
                except DatabaseError as error:
                    raise CommandError(f"Error de base de datos en el estudio {studio.pk}. Repite la simulación.") from error
                copied += 1
                self.stdout.write(f"Estudio {studio.pk} «{studio.nombre}»: logo copiado y aprobado (recurso {resource.pk}).")
                break
            else:
                failures += 1
                self.stderr.write(f"Estudio {studio.pk} «{studio.nombre}»: {' | '.join(errors)}")

        if apply:
            result = f"Aplicado: {copied} logos copiados"
        else:
            result = f"Simulación: {len(pending)} logos por copiar"
        self.stdout.write(
            f"{result}. Estudios sin logo revisados: {len(plan)}. Sin logo de ThePornDB: {without_source}. "
            f"Fallos: {failures}."
        )
