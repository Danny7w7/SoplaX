"""Read-only client and adapters for ThePornDB scenes and performer profiles."""

import json
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.utils.dateparse import parse_date, parse_datetime


PROVEEDOR = "theporndb"
API_BASE = "https://api.theporndb.net"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_SECONDS = 2_147_483_647
validate_https = URLValidator(schemes=["https"])


class ThePornDBError(ValueError):
    pass


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def source_id(value):
    try:
        return str(UUID(str(value)))
    except ValueError:
        raise ThePornDBError("Se requiere un UUID válido de ThePornDB.") from None


def retry_after(value, fallback):
    if value is None:
        return fallback
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return fallback


def fetch_api(path, token):
    if not token.strip():
        raise ThePornDBError("Configura THEPORNDB_API_TOKEN para consultar la API.")
    request = Request(f"{API_BASE}{path}", headers={
        "Accept": "application/json",
        "Authorization": f"Bearer {token.strip()}",
    })
    opener = build_opener(RejectRedirects())
    for attempt in range(3):
        try:
            with opener.open(request, timeout=12) as response:
                return response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as error:
            error.close()
            code = error.code
            delay = retry_after(error.headers.get("Retry-After"), 2 ** attempt)
            if code == 429 and (delay > 5 or attempt == 2):
                raise ThePornDBError("ThePornDB limitó la consulta (HTTP 429). Respeta el plazo indicado por el proveedor.") from None
            if code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise ThePornDBError(f"ThePornDB respondió con HTTP {code}.") from None
            if delay > 5:
                raise ThePornDBError(f"ThePornDB pidió aplazar la consulta (HTTP {code}).") from None
            sleep(delay)
        except OSError:
            if attempt == 2:
                raise ThePornDBError("No se pudo consultar ThePornDB.") from None
            sleep(2 ** attempt)


def read_scene(identifier, *, token="", path=None):
    identifier = source_id(identifier)
    if path is None:
        body = fetch_api(f"/scenes/{identifier}", token)
    else:
        try:
            with Path(path).open("rb") as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except OSError:
            raise ThePornDBError("No se pudo leer el archivo de ThePornDB.") from None
    return parse_scene(decode_response(body), identifier)


def decode_response(body):
    if len(body) > MAX_RESPONSE_BYTES:
        raise ThePornDBError("La respuesta de ThePornDB supera el tamaño permitido.")
    try:
        return record(json.loads(body), "respuesta")
    except ValueError:
        raise ThePornDBError("Se requiere una sola respuesta JSON válida de ThePornDB.") from None


def search_performers(name, *, token):
    query = urlencode({"q": required_text(name, "nombre del actor", 100), "per_page": 10})
    data = decode_response(fetch_api(f"/performers?{query}", token))
    return [
        {"id": source_id(item.get("id")), "nombre": required_text(item.get("name"), "nombre del actor", 100),
         "slug": text(item.get("slug"), 255)}
        for item in rows(data.get("data"), "resultados de actores")[:10]
    ]


def read_performer(identifier, *, token):
    identifier = source_id(identifier)
    payload = decode_response(fetch_api(f"/performers/{identifier}", token))
    data = record(payload.get("data"), "actor")
    performer = parse_performer(data)
    if identifier not in (source_id(data.get("id")), performer["id"]):
        raise ThePornDBError("El UUID de la respuesta no coincide con el perfil solicitado.")
    return performer


def fetch_portrait(url, *, max_bytes):
    url = https_url(url)
    if not url or urlsplit(url).netloc.lower() not in {"cdn.theporndb.net", "thumb.theporndb.net"}:
        raise ThePornDBError("Selecciona un retrato alojado en el CDN de ThePornDB.")
    opener = build_opener(RejectRedirects())
    try:
        with opener.open(Request(url, headers={"Accept": "image/*"}), timeout=8) as response:
            content = response.read(max_bytes + 1)
    except HTTPError as error:
        error.close()
        raise ThePornDBError(f"El CDN de ThePornDB respondió con HTTP {error.code}.") from None
    except OSError:
        raise ThePornDBError("No se pudo obtener el retrato de ThePornDB.") from None
    if not content or len(content) > max_bytes:
        raise ThePornDBError("El retrato está vacío o supera el tamaño permitido.")
    return content


def record(value, label):
    if not isinstance(value, dict):
        raise ThePornDBError(f"Se esperaba un objeto de ThePornDB para {label}.")
    return value


def rows(value, label):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ThePornDBError(f"Se esperaba una lista de ThePornDB para {label}.")
    return [record(item, label) for item in value]


def text(value, limit=None):
    value = value.strip().replace("\x00", "") if isinstance(value, str) else ""
    return value[:limit] if limit is not None else value


def required_text(value, label, limit):
    value = text(value)
    if not value or len(value) > limit:
        raise ThePornDBError(f"El campo {label} está vacío o supera {limit} caracteres.")
    return value


def integer(value, minimum=0, maximum=MAX_SECONDS):
    return value if type(value) is int and minimum <= value <= maximum else None


def seconds_value(value, minimum=0, maximum=MAX_SECONDS):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        number = round(value)
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = float(raw)
        except ValueError:
            return None
        if parsed != parsed or parsed in (float("inf"), float("-inf")):
            return None
        number = round(parsed)
    else:
        return None
    return number if minimum <= number <= maximum else None


def rating(value):
    return value if type(value) in (int, float) and 0 <= value <= 5 else None


def iso_date(value, parser=parse_date):
    if not isinstance(value, str):
        return None
    try:
        parsed = parser(value)
        return parsed.isoformat() if parsed else None
    except ValueError:
        return None


def https_url(value):
    value = text(value)
    if len(value) > 1000:
        return ""
    try:
        validate_https(value)
        if urlsplit(value).username is not None:
            return ""
    except (ValidationError, ValueError):
        return ""
    return value


def resource(tipo, value, *, variante="", orden=0, ancho=None, alto=None):
    return {"tipo": tipo, "url_origen": https_url(value), "variante": variante,
            "orden": orden, "ancho": integer(ancho, minimum=1), "alto": integer(alto, minimum=1)}


def distinct_resources(items):
    found = {}
    for item in items:
        if item["url_origen"]:
            found.setdefault((item["tipo"], item["url_origen"]), item)
    return list(found.values())


def parse_markers(value, duration):
    markers = {}
    for item in rows(value, "marcadores"):
        raw_start = item.get("start_time") if item.get("start_time") is not None else item.get("seconds")
        raw_end = item.get("end_time") if item.get("end_time") is not None else item.get("end_seconds")
        start = seconds_value(raw_start)
        if raw_end in (None, ""):
            end = None
        else:
            end = seconds_value(raw_end)
            if end is None:
                raise ThePornDBError("La escena contiene un marcador con intervalo inválido.")
            if end == 0 and start is not None and start > 0:
                end = None
        primary_tag = item.get("primary_tag")
        fallback_title = primary_tag.get("name") if isinstance(primary_tag, dict) else ""
        title = required_text(item.get("title") or fallback_title, "título de marcador", 200)
        raw_id = item.get("id")
        if type(raw_id) is int and 1 <= raw_id <= 2**63 - 1:
            marker_id = str(raw_id)
        elif isinstance(raw_id, str) and text(raw_id, 160):
            marker_id = text(raw_id, 160)
        elif raw_id is None:
            marker_id = f"{start}:{end if end is not None else ''}:{title[:100]}"[:160]
        else:
            raise ThePornDBError("La escena contiene un marcador con ID inválido.")
        if start is None or marker_id in markers or (end is not None and end < start):
            raise ThePornDBError("La escena contiene un marcador con ID o intervalo inválido.")
        if duration:
            if start >= duration:
                continue
            if end is not None and end > duration:
                end = duration
        markers[marker_id] = {
            "id": marker_id, "titulo": title,
            "inicio": start, "fin": end, "creado": iso_date(item.get("created_at"), parse_datetime),
        }
    return sorted(markers.values(), key=lambda marker: (marker["inicio"], marker["id"]))


def parse_hashes(value):
    hashes = {}
    for item in rows(value, "huellas"):
        kind = item.get("type")
        hash_value = text(item.get("hash")).lower()
        if kind in ("PHASH", "OSHASH") and re.fullmatch(r"[0-9a-f]{16}", hash_value):
            hashes[kind, hash_value] = {
                "algoritmo": kind, "valor": hash_value, "duracion_segundos": integer(item.get("duration"), minimum=1),
                "datos_origen": {
                    "creado": iso_date(item.get("created_at"), parse_datetime),
                    "actualizado": iso_date(item.get("updated_at"), parse_datetime),
                    "aportaciones": integer(item.get("submissions")),
                },
            }
    return list(hashes.values())


def gender(value):
    """Género de ThePornDB («Female», «Male», «Transgender Female»…) en las opciones de SoplaX; vacío si no es claro."""
    label = " ".join(value.lower().replace("-", " ").split()) if isinstance(value, str) else ""
    if not label:
        return ""
    if label.startswith("trans") or label in ("shemale", "ts"):
        return "trans"
    return {"female": "mujer", "woman": "mujer", "male": "hombre", "man": "hombre"}.get(label, "")


def parse_performer(item):
    parent = item.get("parent")
    canonical = record(parent, "perfil principal") if parent is not None else item
    name = required_text(canonical.get("name") or item.get("name"), "nombre del actor", 100)
    extras = canonical.get("extras")
    extras = extras if isinstance(extras, dict) else {}
    photo = https_url(canonical.get("image")) or https_url(item.get("image"))
    media = [resource("retrato", photo), resource("retrato", canonical.get("thumbnail"), variante="miniatura")]
    for poster in rows(canonical.get("posters"), "fotos del perfil"):
        if https_url(poster.get("url")) != photo:
            media.append(resource(
                "galeria", poster.get("url"), orden=integer(poster.get("order"), maximum=32767) or 0,
                ancho=poster.get("width"), alto=poster.get("height"),
            ))
    return {
        "id": source_id(canonical.get("id") or item.get("id")),
        "nombre": name,
        "datos": {
            "slug": text(canonical.get("slug"), 255), "id_numerico": integer(canonical.get("_id"), maximum=2**63 - 1),
            "biografia": text(canonical.get("bio") or item.get("bio"), 6000), "valoracion": rating(canonical.get("rating")),
            "inicio_carrera": integer(extras.get("career_start_year"), minimum=1800, maximum=9999),
            "fin_carrera": integer(extras.get("career_end_year"), minimum=1800, maximum=9999),
            "genero": gender(extras.get("gender")),
        },
        "creditos": [{"nombre": text(item.get("name"), 100), "id": text(item.get("id"), 160),
                      "estudio_id": integer(item.get("site_id"), maximum=2**63 - 1)}],
        "recursos": distinct_resources(media),
    }


def parse_studio(item, studios, ancestors=frozenset()):
    identifier = source_id(item.get("uuid"))
    if identifier in ancestors:
        raise ThePornDBError("ThePornDB devolvió una jerarquía de estudios circular.")
    if identifier in studios:
        return identifier
    if len(ancestors) >= 12:
        raise ThePornDBError("La jerarquía de estudios supera la profundidad admitida.")
    branch = ancestors | {identifier}
    network = parse_studio(record(item["network"], "red"), studios, branch) if item.get("network") else None
    parent = parse_studio(record(item["parent"], "productora superior"), studios, branch) if item.get("parent") else None
    studios[identifier] = {
        "id": identifier, "nombre": required_text(item.get("name"), "nombre del estudio", 150),
        "datos": {
            "nombre_corto": text(item.get("short_name"), 100),
            "id_numerico": integer(item.get("id"), maximum=2**63 - 1),
            "descripcion": text(item.get("description"), 6000), "url": https_url(item.get("url")),
            "valoracion": rating(item.get("rating")), "red": network, "superior": parent,
        },
        "recursos": distinct_resources([resource("logo", item.get("logo")), resource("portada", item.get("poster"))]),
    }
    return identifier


def scene_resources(data):
    media = [
        resource("imagen", data.get("image")), resource("imagen", data.get("back_image"), variante="reverso"),
        resource("portada", data.get("poster_image")), resource("portada", data.get("poster")),
        resource("trailer", data.get("trailer")),
    ]
    for key, kind in (("posters", "portada"), ("background", "fondo"), ("background_back", "fondo")):
        variants = record(data.get(key) or {}, key)
        for variant in ("full", "large", "medium", "small"):
            label = f"reverso {variant}" if key == "background_back" else variant
            media.append(resource(kind, variants.get(variant), variante=label))
    return distinct_resources(media)


def parse_scene(payload, identifier):
    data = record(record(payload, "respuesta").get("data"), "escena")
    if source_id(data.get("id")) != identifier:
        raise ThePornDBError("El UUID de la respuesta no coincide con la escena solicitada.")
    if data.get("type") not in (None, "Scene"):
        raise ThePornDBError("La referencia debe corresponder a una escena de ThePornDB.")
    duration = data.get("duration")
    if duration is not None and integer(duration) is None:
        raise ThePornDBError("La duración de la escena es inválida.")
    release_date = iso_date(data.get("date"))
    if data.get("date") and release_date is None:
        raise ThePornDBError("La fecha de estreno es inválida.")
    title = required_text(data.get("title"), "título original", 255)

    performers = {}
    for row in rows(data.get("performers"), "reparto"):
        performer = parse_performer(row)
        if performer["id"] in performers:
            performers[performer["id"]]["creditos"].extend(performer["creditos"])
        else:
            performers[performer["id"]] = performer

    studios = {}
    studio_id = parse_studio(record(data["site"], "estudio"), studios) if data.get("site") else None
    tags = {}
    for item in rows(data.get("tags"), "etiquetas"):
        name = text(item.get("name"), 150)
        if not name:
            continue
        external_uuid = text(item.get("uuid"), 36)
        external_number = integer(item.get("id"), maximum=2**63 - 1)
        tag_id = external_uuid or (str(external_number) if external_number is not None else name.casefold()[:160])
        tags[tag_id] = {"id": tag_id, "nombre": name,
                        "datos": {"uuid": external_uuid or None, "id_numerico": external_number}}

    raw_markers = data.get("markers")
    if raw_markers is None:
        raw_markers = payload.get("markers")
    markers = parse_markers(raw_markers, duration)
    return {
        "proveedor": PROVEEDOR, "id": identifier, "nombre": title,
        "datos": {
            "titulo_original": title, "descripcion_original": text(data.get("description"), 12000),
            "id_numerico": integer(data.get("_id"), maximum=2**63 - 1),
            "id_publicacion_original": text(str(data["external_id"]), 160) if data.get("external_id") is not None else None,
            "slug_externo": text(data.get("slug"), 255), "tipo_contenido": text(data.get("type"), 24),
            "fecha_estreno": release_date, "duracion_segundos": duration or None, "valoracion": rating(data.get("rating")),
            "sitio_id": integer(data.get("site_id"), maximum=2**63 - 1), "url_origen": https_url(data.get("url")),
            "formato": text(data.get("format"), 100) or None, "sku": text(data.get("sku"), 160) or None,
            "creado": iso_date(data.get("created"), parse_datetime),
            "actualizado": iso_date(data.get("last_updated"), parse_datetime),
            "estudio": studio_id, "reparto": list(performers), "etiquetas": list(tags), "marcadores": markers,
        },
        "actores": list(performers.values()), "estudios": list(studios.values()), "etiquetas": list(tags.values()),
        "marcadores": markers, "huellas": parse_hashes(data.get("hashes")), "recursos": scene_resources(data),
    }
