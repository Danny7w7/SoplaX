import os
from collections import Counter
from time import sleep

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, router

from app.metadata_models import ReferenciaMetadatos
from app.models import Actor, EstadoRevision
from app.theporndb import PROVEEDOR, ThePornDBError, read_performer

ETIQUETAS = dict(Actor.Genero.choices)


def actors_without_gender(using, actor_ids=None):
    """Perfiles vigentes sin género con un perfil de ThePornDB vinculado, cada uno con su referencia más antigua."""
    references = (
        ReferenciaMetadatos.objects.using(using)
        .select_related("actor")
        .filter(proveedor=PROVEEDOR, tipo=ReferenciaMetadatos.Tipo.ACTOR, actor__genero="")
        .exclude(estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO))
        .exclude(actor__estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO))
        .exclude(identificador="")
        .order_by("actor_id", "pk")
    )
    if actor_ids:
        references = references.filter(actor_id__in=actor_ids)
    plan = {}
    for reference in references:
        plan.setdefault(reference.actor_id, (reference.actor, reference))
    return list(plan.values())


class Command(BaseCommand):
    help = (
        "Completa el género de los actores que aún no lo tienen con el dato de su perfil de ThePornDB. "
        "Usa primero el dato guardado en la referencia y solo consulta la API si falta. Simula por defecto."
    )

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Muestra el plan sin escribir.")
        mode.add_argument("--aplicar", action="store_true", help="Guarda el género en cada perfil.")
        parser.add_argument("--actor", type=int, action="append", help="Limita el relleno a este ID (repetible).")
        parser.add_argument("--limite", type=int, default=0, help="Máximo de actores a procesar (0 = sin límite).")
        parser.add_argument("--pausa", type=float, default=0.5, help="Segundos entre consultas a la API.")
        parser.add_argument("--sin-api", action="store_true", help="Usa solo los datos ya guardados; no consulta ThePornDB.")

    def handle(self, *args, **options):
        apply = options["aplicar"]
        if options["limite"] < 0 or options["pausa"] < 0:
            raise CommandError("--limite y --pausa no admiten valores negativos.")
        using = router.db_for_write(Actor)
        token = os.getenv("THEPORNDB_API_TOKEN", "")
        use_api = not options["sin_api"]
        if use_api and not token.strip():
            raise CommandError("Configura THEPORNDB_API_TOKEN o usa --sin-api.")
        try:
            pending = actors_without_gender(using, options["actor"])
        except DatabaseError as error:
            raise CommandError("Comprueba la conexión y las migraciones del catálogo de SoplaX.") from error
        if options["limite"]:
            pending = pending[: options["limite"]]

        totals, unknown, failures, queried = Counter(), 0, 0, 0
        for actor, reference in pending:
            value = (reference.datos or {}).get("genero", "")
            if not value and use_api:
                if queried and options["pausa"]:
                    sleep(options["pausa"])
                queried += 1
                try:
                    value = read_performer(reference.identificador, token=token)["datos"]["genero"]
                except ThePornDBError as error:
                    failures += 1
                    self.stderr.write(f"Actor {actor.pk} «{actor.nombre}»: {error}")
                    continue
            if value not in ETIQUETAS:
                unknown += 1
                self.stdout.write(f"Actor {actor.pk} «{actor.nombre}»: ThePornDB no indica un género claro.")
                continue
            totals[value] += 1
            if not apply:
                self.stdout.write(f"Actor {actor.pk} «{actor.nombre}»: se marcaría como {ETIQUETAS[value]}.")
                continue
            try:
                updated = Actor.objects.using(using).filter(pk=actor.pk, genero="").update(genero=value)
            except DatabaseError as error:
                raise CommandError(f"Error de base de datos en el actor {actor.pk}. Repite la simulación.") from error
            if updated:
                self.stdout.write(f"Actor {actor.pk} «{actor.nombre}»: marcado como {ETIQUETAS[value]}.")
            else:
                totals[value] -= 1
                self.stdout.write(f"Actor {actor.pk} «{actor.nombre}»: ya tenía género; se deja como está.")

        resumen = ", ".join(f"{ETIQUETAS[key]}: {totals[key]}" for key in ETIQUETAS)
        restantes = Actor.objects.using(using).filter(genero="").exclude(
            estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO),
        ).count() - (0 if apply else sum(totals.values()))
        self.stdout.write(
            f"{'Aplicado' if apply else 'Simulación'}: {resumen}. Sin género claro: {unknown}. "
            f"Fallos de la API: {failures}. Consultas a la API: {queried}. "
            f"Perfiles que quedan sin género para marcar a mano: {restantes}."
        )
