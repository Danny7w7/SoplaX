import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from app.models import Categoria, PortadaCategoria, RedireccionCategoria, ReferenciaMetadatos

CAMPOS_TEXTO = ("nombre_es", "descripcion", "descripcion_es")


def leer_plan(ruta):
    try:
        datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CommandError(f"No se pudo leer {ruta}: {error}") from error
    if not isinstance(datos, dict) or set(datos) - {"unir", "renombrar"}:
        raise CommandError("El archivo debe ser un objeto con las claves «unir» y/o «renombrar».")
    return datos.get("unir", []), datos.get("renombrar", [])


def validar(uniones, renombres):
    """Valida el archivo completo y devuelve las operaciones resueltas; no escribe nada."""
    errores = []
    por_slug = {item.slug: item for item in Categoria.objects.all()}
    origenes = set()
    plan_uniones = []
    for posicion, entrada in enumerate(uniones, 1):
        etiqueta = f"unir[{posicion}]"
        if not isinstance(entrada, dict) or set(entrada) != {"origen", "destino"}:
            errores.append(f"{etiqueta}: debe tener solo «origen» y «destino».")
            continue
        origen, destino = por_slug.get(entrada["origen"]), por_slug.get(entrada["destino"])
        if origen is None or destino is None:
            errores.append(f"{etiqueta}: no existe la categoría {entrada['origen'] if origen is None else entrada['destino']!r}.")
            continue
        if origen.pk == destino.pk:
            errores.append(f"{etiqueta}: origen y destino son la misma categoría.")
            continue
        if origen.slug in origenes:
            errores.append(f"{etiqueta}: «{origen.slug}» ya se une en otra entrada.")
            continue
        origenes.add(origen.slug)
        plan_uniones.append((origen, destino))
    for posicion, (_origen, destino) in enumerate(plan_uniones, 1):
        if destino.slug in origenes:
            errores.append(f"unir[{posicion}]: el destino «{destino.slug}» también se retira en este archivo.")

    plan_renombres = []
    nombres = {item.nombre.casefold(): item.pk for item in por_slug.values() if item.slug not in origenes}
    slugs_ocupados = set(por_slug) - origenes
    for posicion, entrada in enumerate(renombres, 1):
        etiqueta = f"renombrar[{posicion}]"
        if not isinstance(entrada, dict) or "slug" not in entrada or set(entrada) - {"slug", "nuevo_slug", "nombre", "nombre_es"}:
            errores.append(f"{etiqueta}: requiere «slug» y admite «nuevo_slug», «nombre» y «nombre_es».")
            continue
        categoria = por_slug.get(entrada["slug"])
        if categoria is None or categoria.slug in origenes:
            errores.append(f"{etiqueta}: no existe o se retira la categoría {entrada['slug']!r}.")
            continue
        cambios = {}
        nuevo_slug = (entrada.get("nuevo_slug") or "").strip()
        if nuevo_slug and nuevo_slug != categoria.slug:
            if nuevo_slug in slugs_ocupados or nuevo_slug in origenes:
                errores.append(f"{etiqueta}: el slug «{nuevo_slug}» ya está en uso.")
                continue
            slugs_ocupados.add(nuevo_slug)
            cambios["slug"] = nuevo_slug
        nombre = " ".join((entrada.get("nombre") or "").split())
        if nombre and nombre != categoria.nombre:
            if len(nombre) > 100 or nombres.get(nombre.casefold(), categoria.pk) != categoria.pk:
                errores.append(f"{etiqueta}: el nombre «{nombre}» es demasiado largo o ya existe.")
                continue
            nombres[nombre.casefold()] = categoria.pk
            cambios["nombre"] = nombre
        if "nombre_es" in entrada:
            nombre_es = " ".join(str(entrada["nombre_es"]).split())
            if len(nombre_es) > 100:
                errores.append(f"{etiqueta}: nombre_es supera 100 caracteres.")
                continue
            if nombre_es != categoria.nombre_es:
                cambios["nombre_es"] = nombre_es
        if cambios:
            plan_renombres.append((categoria, cambios))
    if errores:
        raise CommandError("El archivo tiene errores; no se aplicó nada:\n" + "\n".join(errores))
    return plan_uniones, plan_renombres


def unir(origen, destino):
    videos = list(origen.videos.values_list("pk", flat=True))
    if videos:
        destino.videos.add(*videos)
    ReferenciaMetadatos.objects.filter(categoria=origen).update(categoria=destino)
    PortadaCategoria.objects.filter(categoria=origen).update(categoria=destino)
    RedireccionCategoria.objects.filter(destino=origen).update(destino=destino)
    campos = []
    for campo in CAMPOS_TEXTO:
        if not getattr(destino, campo) and getattr(origen, campo):
            setattr(destino, campo, getattr(origen, campo))
            campos.append(campo)
    alias = [a.strip() for a in f"{destino.alias_marcadores},{origen.alias_marcadores}".split(",") if a.strip()]
    alias = ", ".join(dict.fromkeys(alias))
    if alias != destino.alias_marcadores and len(alias) <= 500:
        destino.alias_marcadores = alias
        campos.append("alias_marcadores")
    if campos:
        destino.save(update_fields=campos)
    slug, nombre = origen.slug, origen.nombre
    origen.delete()
    RedireccionCategoria.objects.update_or_create(slug=slug, defaults={"nombre": nombre, "destino": destino})
    return len(videos)


def renombrar(categoria, cambios):
    if "slug" in cambios or "nombre" in cambios:
        RedireccionCategoria.objects.update_or_create(
            slug=categoria.slug, defaults={"nombre": categoria.nombre, "destino": categoria},
        )
    for campo, valor in cambios.items():
        setattr(categoria, campo, valor)
    categoria.save(update_fields=list(cambios))
    if "slug" in cambios:
        RedireccionCategoria.objects.filter(slug=categoria.slug).delete()


class Command(BaseCommand):
    help = (
        "Une categorías duplicadas (mueve videos, referencias y portadas al destino, retira el origen y deja "
        "un 301 desde su URL) y renombra categorías. Valida todo el archivo antes de escribir y simula por defecto."
    )

    def add_arguments(self, parser):
        parser.add_argument("archivo", help="JSON con las listas «unir» y/o «renombrar».")
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Muestra el plan sin escribir (predeterminado).")
        mode.add_argument("--aplicar", action="store_true", help="Aplica todo en una sola transacción.")

    def handle(self, *args, **options):
        uniones, renombres = validar(*leer_plan(options["archivo"]))
        for origen, destino in uniones:
            self.stdout.write(
                f"Unir «{origen.nombre}» ({origen.slug}, {origen.videos.count()} videos) → «{destino.nombre}» ({destino.slug}); "
                f"301 desde /categories/{origen.slug}/"
            )
        for categoria, cambios in renombres:
            detalle = ", ".join(f"{campo}: «{getattr(categoria, campo)}» → «{valor}»" for campo, valor in cambios.items())
            self.stdout.write(f"Renombrar {categoria.slug}: {detalle}")
        if not options["aplicar"]:
            self.stdout.write(f"Simulación: {len(uniones)} uniones y {len(renombres)} renombres. Usa --aplicar para guardar.")
            return
        with transaction.atomic():
            movidos = sum(unir(origen, destino) for origen, destino in uniones)
            for categoria, cambios in renombres:
                renombrar(categoria, cambios)
        self.stdout.write(self.style.SUCCESS(
            f"Aplicadas {len(uniones)} uniones ({movidos} asignaciones de video) y {len(renombres)} renombres."
        ))
