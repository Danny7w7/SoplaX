"""Exporta y reescribe los títulos y descripciones de los videos mediante la API de SoplaX.

    set SOPLAX_API_TOKEN=...
    python scripts/textos_videos.py exportar .local/textos/originales.json
    python scripts/textos_videos.py aplicar .local/textos/nuevos.json --dry-run
    python scripts/textos_videos.py aplicar .local/textos/nuevos.json

El archivo de `aplicar` es una lista de objetos con `id` y los campos a cambiar
(`nombre`, `descripcion`, `nombre_es`, `descripcion_es`). Guarda los datos del sitio en
`.local/`, que Git ignora.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CAMPOS = {"nombre": 100, "descripcion": 1000, "nombre_es": 100, "descripcion_es": 1000}


def solicitud(base, metodo, ruta, cuerpo=None):
    token = os.environ.get("SOPLAX_API_TOKEN", "")
    if not token:
        sys.exit("Falta SOPLAX_API_TOKEN en el entorno.")
    datos = json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else None
    for intento in range(5):
        peticion = urllib.request.Request(f"{base}{ruta}", data=datos, method=metodo, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "soplax-textos/1",
        })
        try:
            with urllib.request.urlopen(peticion, timeout=60) as respuesta:
                return json.load(respuesta)
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 503) and intento < 4:
                time.sleep(int(exc.headers.get("Retry-After") or 10))
                continue
            sys.exit(f"{metodo} {ruta}: {exc.code} {exc.read().decode('utf-8', 'replace')}")
    return None


def exportar(base, destino):
    videos, pagina = [], 1
    while pagina:
        datos = solicitud(base, "GET", f"/api/v1/videos/?por_pagina=100&pagina={pagina}")
        videos.extend(datos["resultados"])
        pagina = datos["siguiente"]
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(videos, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(videos)} videos exportados a {destino}")


def validar(entradas):
    errores, vistos = [], set()
    for posicion, entrada in enumerate(entradas):
        if not isinstance(entrada, dict) or not isinstance(entrada.get("id"), int):
            errores.append(f"#{posicion}: falta un id numérico")
            continue
        if entrada["id"] in vistos:
            errores.append(f"id {entrada['id']}: repetido")
        vistos.add(entrada["id"])
        for campo, valor in entrada.items():
            if campo == "id":
                continue
            if campo not in CAMPOS:
                errores.append(f"id {entrada['id']}: campo desconocido {campo}")
            elif not isinstance(valor, str) or len(valor.strip()) > CAMPOS[campo] or (
                not valor.strip() and campo in ("nombre", "descripcion")
            ):
                errores.append(f"id {entrada['id']}: {campo} vacío o de más de {CAMPOS[campo]} caracteres")
    titulos = [entrada.get("nombre", "").strip().casefold() for entrada in entradas if entrada.get("nombre")]
    repetidos = {titulo for titulo in titulos if titulos.count(titulo) > 1}
    errores.extend(f"título repetido: {titulo}" for titulo in sorted(repetidos))
    return errores


def aplicar(base, origen, simular):
    entradas = json.loads(origen.read_text(encoding="utf-8"))
    if errores := validar(entradas):
        sys.exit("Archivo inválido:\n" + "\n".join(errores))
    for entrada in entradas:
        campos = {campo: valor.strip() for campo, valor in entrada.items() if campo != "id"}
        if simular:
            print(f"[dry-run] {entrada['id']}: {', '.join(campos)} · {campos.get('nombre', '')}")
            continue
        resultado = solicitud(base, "PATCH", f"/api/v1/videos/{entrada['id']}/", campos)
        print(f"{entrada['id']}: {', '.join(resultado['cambiados']) or 'sin cambios'} · {resultado['url']}")
    print(f"{len(entradas)} videos {'revisados' if simular else 'procesados'}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="https://soplax.com")
    sub = parser.add_subparsers(dest="accion", required=True)
    sub.add_parser("exportar").add_argument("archivo", type=Path)
    aplicar_parser = sub.add_parser("aplicar")
    aplicar_parser.add_argument("archivo", type=Path)
    aplicar_parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    base = args.base.rstrip("/")
    if args.accion == "exportar":
        exportar(base, args.archivo)
    else:
        aplicar(base, args.archivo, args.dry_run)


if __name__ == "__main__":
    main()
