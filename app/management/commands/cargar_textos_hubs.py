import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from app.models import Actor, Categoria, Estudio

# Campos editables por tipo de hub y su largo máximo (None = sin límite propio del modelo).
TIPOS = {
    "categorias": (Categoria, "slug", {"nombre_es": 100, "descripcion": 1000, "descripcion_es": 1000}),
    "actores": (Actor, "id", {"biografia": None, "biografia_es": None}),
    "estudios": (Estudio, "id", {"descripcion": None, "descripcion_es": None}),
}


def leer_plan(ruta):
    try:
        datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CommandError(f"No se pudo leer {ruta}: {error}") from error
    if not isinstance(datos, dict) or set(datos) - set(TIPOS):
        raise CommandError(f"El archivo debe ser un objeto con las claves {', '.join(TIPOS)}.")
    return datos


def preparar_cambios(datos):
    """Devuelve [(objeto, {campo: (antes, después)})] solo con lo que cambia; valida todo antes de escribir."""
    cambios, errores = [], []
    for tipo, entradas in datos.items():
        modelo, clave, campos = TIPOS[tipo]
        if not isinstance(entradas, list):
            errores.append(f"{tipo}: debe ser una lista.")
            continue
        for posicion, entrada in enumerate(entradas, 1):
            etiqueta = f"{tipo}[{posicion}]"
            if not isinstance(entrada, dict) or clave not in entrada:
                errores.append(f"{etiqueta}: falta «{clave}».")
                continue
            desconocidos = set(entrada) - set(campos) - {clave}
            if desconocidos:
                errores.append(f"{etiqueta}: campos no admitidos {sorted(desconocidos)}.")
                continue
            objeto = modelo.objects.filter(**{clave: entrada[clave]}).first()
            if objeto is None:
                errores.append(f"{etiqueta}: no existe {clave}={entrada[clave]!r}.")
                continue
            diferencias = {}
            for campo, largo in campos.items():
                if campo not in entrada:
                    continue
                valor = entrada[campo]
                if not isinstance(valor, str):
                    errores.append(f"{etiqueta}.{campo}: debe ser texto.")
                    continue
                valor = valor.strip()
                if largo and len(valor) > largo:
                    errores.append(f"{etiqueta}.{campo}: {len(valor)} caracteres (máximo {largo}).")
                    continue
                if valor != getattr(objeto, campo):
                    diferencias[campo] = (getattr(objeto, campo), valor)
            if diferencias:
                cambios.append((objeto, diferencias))
    if errores:
        raise CommandError("El archivo tiene errores; no se aplicó nada:\n" + "\n".join(errores))
    return cambios


def recortar(texto, largo=70):
    texto = " ".join((texto or "").split())
    return texto if len(texto) <= largo else f"{texto[:largo - 1]}…"


class Command(BaseCommand):
    help = (
        "Carga nombres y textos propios (EN y ES) de categorías, actores y estudios desde un JSON. "
        "Valida todo el archivo antes de escribir y simula por defecto."
    )

    def add_arguments(self, parser):
        parser.add_argument("archivo", help="JSON con las claves categorias, actores y/o estudios.")
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Muestra los cambios sin escribir (predeterminado).")
        mode.add_argument("--aplicar", action="store_true", help="Guarda los cambios en una sola transacción.")

    def handle(self, *args, **options):
        cambios = preparar_cambios(leer_plan(options["archivo"]))
        for objeto, diferencias in cambios:
            self.stdout.write(f"{type(objeto).__name__} {objeto.pk} «{objeto}»")
            for campo, (antes, despues) in diferencias.items():
                self.stdout.write(f"  {campo}: «{recortar(antes)}» → «{recortar(despues)}»")
        total = sum(len(diferencias) for _, diferencias in cambios)
        if not options["aplicar"]:
            self.stdout.write(f"Simulación: {len(cambios)} registros y {total} campos cambiarían. Usa --aplicar para guardar.")
            return
        with transaction.atomic():
            for objeto, diferencias in cambios:
                for campo, (_antes, despues) in diferencias.items():
                    setattr(objeto, campo, despues)
                campos = list(diferencias)
                if isinstance(objeto, Actor):
                    campos.append("actualizado_en")
                objeto.save(update_fields=campos)
        self.stdout.write(self.style.SUCCESS(f"Guardados {len(cambios)} registros y {total} campos."))
