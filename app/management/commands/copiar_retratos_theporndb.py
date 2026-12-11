from time import sleep

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, router, transaction
from django.db.models import Case, IntegerField, Q, Value, When
from django.forms import ValidationError

from app.models import Actor, EstadoRevision, RecursoMetadato
from app.theporndb import PROVEEDOR, ThePornDBError, fetch_portrait
from app.video_uploads import MIB, THUMBNAIL_LIMIT_MIB, store_video_uploads, validate_thumbnail_upload


def actors_without_portrait(using, actor_ids=None):
    """Perfiles vigentes sin un retrato propio aprobado."""
    published = RecursoMetadato.objects.using(using).filter(
        tipo=RecursoMetadato.Tipo.RETRATO, estado=EstadoRevision.APROBADO,
    ).exclude(archivo="").exclude(autorizacion="").values("actor_id")
    actors = (
        Actor.objects.using(using)
        .exclude(estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO))
        .exclude(pk__in=published)
    )
    if actor_ids:
        actors = actors.filter(pk__in=actor_ids)
    return actors.order_by("pk")


def portrait_candidates(actor, using):
    """Retratos de ThePornDB aún sin copiar: primero la imagen principal y después la miniatura."""
    return list(
        RecursoMetadato.objects.using(using)
        .select_related("referencia")
        .filter(actor=actor, tipo=RecursoMetadato.Tipo.RETRATO, archivo="")
        .exclude(url_origen="")
        .exclude(estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO))
        .filter(Q(referencia__isnull=True) | Q(referencia__proveedor=PROVEEDOR))
        .annotate(secundario=Case(When(variante="", then=Value(0)), default=Value(1), output_field=IntegerField()))
        .order_by("secundario", "orden", "pk")
    )


def authorization_for(resource):
    reference = resource.referencia
    identifier = reference.identificador if reference is not None else resource.url_origen
    return f"ThePornDB · {identifier}"[:240]


def copy_portrait(resource, *, using):
    content = fetch_portrait(resource.url_origen, max_bytes=THUMBNAIL_LIMIT_MIB * MIB)
    resource.archivo = validate_thumbnail_upload(SimpleUploadedFile("retrato", content))
    resource.autorizacion = resource.autorizacion.strip() or authorization_for(resource)
    resource.estado = EstadoRevision.APROBADO
    with store_video_uploads(resource, fields=("archivo",)), transaction.atomic(using=using):
        updated = RecursoMetadato.objects.using(using).filter(pk=resource.pk, archivo="").update(
            archivo=resource.archivo.name, autorizacion=resource.autorizacion, estado=resource.estado,
        )
        if updated != 1:
            raise CommandError("El recurso cambió durante la copia.")


class Command(BaseCommand):
    help = (
        "Copia al almacenamiento de SoplaX el retrato de ThePornDB de los actores que aún no tienen foto "
        "y lo aprueba. Simula por defecto."
    )

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Muestra el plan de solo lectura.")
        mode.add_argument("--aplicar", action="store_true", help="Descarga, guarda y aprueba los retratos.")
        parser.add_argument("--actor", type=int, action="append", help="Limita la copia a este ID (repetible).")
        parser.add_argument("--limite", type=int, default=0, help="Máximo de actores a procesar (0 = sin límite).")
        parser.add_argument("--pausa", type=float, default=0.5, help="Segundos entre descargas al CDN.")

    def handle(self, *args, **options):
        apply = options["aplicar"]
        if options["limite"] < 0 or options["pausa"] < 0:
            raise CommandError("--limite y --pausa no admiten valores negativos.")
        using = router.db_for_write(RecursoMetadato)
        try:
            actors = list(actors_without_portrait(using, options["actor"]))
            plan = [(actor, portrait_candidates(actor, using)) for actor in actors]
        except DatabaseError as error:
            raise CommandError("Comprueba la conexión y las migraciones del catálogo de SoplaX.") from error

        pending = [(actor, candidates) for actor, candidates in plan if candidates]
        without_source = len(plan) - len(pending)
        if options["limite"]:
            pending = pending[: options["limite"]]

        copied, failures = 0, 0
        for index, (actor, candidates) in enumerate(pending):
            if not apply:
                self.stdout.write(f"Actor {actor.pk} «{actor.nombre}»: copiaría {candidates[0].url_origen}")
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
                    raise CommandError(f"Error de base de datos en el actor {actor.pk}. Repite la simulación.") from error
                copied += 1
                self.stdout.write(f"Actor {actor.pk} «{actor.nombre}»: retrato copiado y aprobado (recurso {resource.pk}).")
                break
            else:
                failures += 1
                self.stderr.write(f"Actor {actor.pk} «{actor.nombre}»: {' | '.join(errors)}")

        if apply:
            result = f"Aplicado: {copied} retratos copiados"
        else:
            result = f"Simulación: {len(pending)} retratos por copiar"
        self.stdout.write(
            f"{result}. Actores sin foto revisados: {len(plan)}. Sin retrato de ThePornDB: {without_source}. "
            f"Fallos: {failures}."
        )
