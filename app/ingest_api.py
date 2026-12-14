import json
import logging
import re
from contextlib import ExitStack
from functools import wraps
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError
from django import forms
from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.core.exceptions import RequestDataTooBig, TooManyFieldsSent, TooManyFilesSent
from django.core.management.base import CommandError
from django.core.paginator import Paginator
from django.db import DatabaseError, router, transaction
from django.db.models import Prefetch
from django.http import JsonResponse, QueryDict
from django.http.multipartparser import MultiPartParserError
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django_ratelimit.core import is_ratelimited
from redis.exceptions import RedisError

from .ingest_models import huella_token_ingesta
from .metadata_import import plan_import
from .models import (
    Actor, CargaIngesta, Categoria, CredencialIngesta, DerechosVideo, EstadoRevision, Estudio, Idioma, Postura,
    RecursoMetadato, ReferenciaMetadatos, Videos,
)
from .theporndb import MAX_RESPONSE_BYTES, PROVEEDOR, ThePornDBError, https_url, parse_scene, source_id
from .video_markers import MAX_MARCADORES, PREFIJO_MARCADORES, MarcadoresFormSet
from .video_uploads import VideoUploadForm, guardar_video_cargado, store_video_uploads, upload_errors, validate_thumbnail_upload


logger = logging.getLogger(__name__)
TOKEN = re.compile(r"Bearer ([0-9a-f]{64})", re.ASCII | re.IGNORECASE)
MAX_METADATA_BYTES = 64 * 1024
CATALOGS = {"actores": Actor, "categorias": Categoria, "posturas": Postura, "idiomas": Idioma, "estudios": Estudio}
VIDEO_FIELDS = {
    "nombre": str, "descripcion": str, "es_premium": bool, "fecha_estreno": str,
    "idioma": int, "estudio": int, "duracion_original_segundos": int,
    "actores": list, "categorias": list, "posturas": list, "marcadores": list, "saltos": list,
}
MARKER_FIELDS = {"titulo": str, "inicio": int, "fin": int}
# Textos editables por PATCH: campo → (longitud máxima, admite vacío).
TEXT_FIELDS = {"nombre": (100, False), "descripcion": (1000, False), "nombre_es": (100, True), "descripcion_es": (1000, True)}
MAX_TEXT_BYTES = 16 * 1024
MAX_SALTOS = 500
MAX_SEGUNDOS_VIDEO = 24 * 3600


class EntradaIngestaError(ValueError):
    pass


def error(codigo, mensaje, *, status, campos=None):
    detail = {"codigo": codigo, "mensaje": mensaje}
    if campos:
        detail["campos"] = campos
    return JsonResponse({"error": detail}, status=status)


def api_access(view):
    @csrf_exempt
    @never_cache
    @wraps(view)
    def authenticated(request, *args, **kwargs):
        try:
            match = TOKEN.fullmatch(request.headers.get("Authorization", ""))
            credential = None
            if match:
                credential = CredencialIngesta.objects.select_related("usuario").filter(
                    huella=huella_token_ingesta(match[1]), activa=True, usuario__is_staff=True, usuario__is_active=True,
                ).first()
            if credential is None:
                response = error("sin_credencial", "Se requiere una credencial activa de API.", status=401)
                response.headers["WWW-Authenticate"] = 'Bearer realm="SoplaX"'
                return response
            request.ingest_user = credential.usuario
            group, rate = {
                "POST": ("ingesta-escritura", "12/m"), "PATCH": ("ingesta-textos", "60/m"),
            }.get(request.method, ("ingesta-consulta", "120/m"))
            limited = is_ratelimited(
                request, group=group, key=lambda _group, request: str(request.ingest_user.pk), rate=rate, increment=True,
            )
            if limited:
                response = error("limite_de_solicitudes", "Espera antes de repetir la solicitud.", status=429)
                response.headers["Retry-After"] = "60"
                return response
            return view(request, *args, **kwargs)
        except RedisError:
            return error("servicio_no_disponible", "La API está temporalmente ocupada.", status=503)
        except EntradaIngestaError as exc:
            return error("datos_invalidos", str(exc), status=400)
        except (RequestDataTooBig, TooManyFilesSent, TooManyFieldsSent):
            return error("carga_demasiado_grande", "La solicitud supera los límites de carga.", status=413)
        except MultiPartParserError:
            return error("multipart_invalido", "Envío multipart inválido.", status=400)
        except (DatabaseError, OSError, BotoCoreError, ClientError):
            logger.exception("Error en la API de ingesta.")
            return error("servicio_no_disponible", "No se pudo completar la operación. Reintenta con la misma clave.", status=503)

    return authenticated


def forbidden():
    return error("sin_permiso", "La cuenta de la credencial no tiene permiso para esta operación.", status=403)


def not_found():
    return error("no_encontrado", "El registro solicitado no está disponible.", status=404)


def multipart_error():
    return error("tipo_no_admitido", "Envía los archivos en multipart/form-data.", status=415)


def leer_metadatos(request):
    raw = request.POST.get("metadatos", "{}")
    if len(raw.encode("utf-8")) > MAX_METADATA_BYTES:
        raise EntradaIngestaError("Los metadatos deben ocupar como máximo 64 KiB.")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise EntradaIngestaError("metadatos debe ser un objeto JSON válido.") from exc
    if not isinstance(data, dict) or data.keys() - VIDEO_FIELDS.keys():
        raise EntradaIngestaError("metadatos contiene campos ajenos al catálogo de videos.")
    for field, value in data.items():
        optional = field in ("fecha_estreno", "idioma", "estudio", "duracion_original_segundos")
        if value is None and optional:
            continue
        if type(value) is not VIDEO_FIELDS[field]:
            raise EntradaIngestaError(f"Tipo inválido en {field}.")
        if field in ("actores", "categorias", "posturas") and (
            len(value) > 200 or any(type(pk) is not int or not 0 < pk <= 2**63 - 1 for pk in value)
        ):
            raise EntradaIngestaError(f"{field} admite hasta 200 identificadores numéricos.")
        if field in ("idioma", "estudio") and not 0 < value <= 2**63 - 1:
            raise EntradaIngestaError(f"Identificador inválido en {field}.")
    if "saltos" in data:
        data["saltos"] = leer_saltos(data["saltos"])
    return data


def leer_saltos(values):
    """Cortes [inicio, segundos] del MP4 donde el origen perdió contenido y el video salta."""
    if len(values) > MAX_SALTOS:
        raise EntradaIngestaError(f"Envía como máximo {MAX_SALTOS} saltos.")
    saltos = []
    for index, value in enumerate(values):
        if (
            not isinstance(value, list) or len(value) != 2
            or any(type(number) not in (int, float) for number in value)
            or not 0 <= value[0] <= MAX_SEGUNDOS_VIDEO or not 0 < value[1] <= MAX_SEGUNDOS_VIDEO
        ):
            raise EntradaIngestaError(f"Salto {index + 1} inválido. Usa [inicio, segundos] en segundos.")
        saltos.append([round(float(value[0]), 3), round(float(value[1]), 3)])
    return sorted(saltos)


def datos_formulario(data):
    values = QueryDict(mutable=True)
    for key, value in data.items():
        if isinstance(value, list):
            values.setlist(key, [str(pk) for pk in value])
        elif value is not None:
            values[key] = value
    return values


def preparar_marcadores(values, video, user):
    if len(values) > MAX_MARCADORES:
        raise EntradaIngestaError(f"Envía como máximo {MAX_MARCADORES} marcadores.")
    data = {f"{PREFIJO_MARCADORES}-TOTAL_FORMS": len(values), f"{PREFIJO_MARCADORES}-INITIAL_FORMS": 0}
    for index, marker in enumerate(values):
        if not isinstance(marker, dict) or marker.keys() - MARKER_FIELDS.keys() or not {"titulo", "inicio"} <= marker.keys():
            raise EntradaIngestaError(f"Marcador {index + 1} inválido. Usa titulo, inicio y fin opcional.")
        for field, value in marker.items():
            if value is None and field == "fin":
                continue
            if type(value) is not MARKER_FIELDS[field]:
                raise EntradaIngestaError(f"Tipo inválido en el marcador {index + 1}.")
            data[f"{PREFIJO_MARCADORES}-{index}-{field}"] = value
    return MarcadoresFormSet(data, instance=video, prefix=PREFIJO_MARCADORES, usuario=user)


def rechazar_archivos_extra(request, fields):
    if set(request.FILES) - fields or any(len(files) != 1 for _, files in request.FILES.lists()):
        raise EntradaIngestaError("Envía un archivo por campo admitido.")


def clave_ingesta(request):
    try:
        return UUID(request.headers.get("Idempotency-Key", ""))
    except ValueError as exc:
        raise EntradaIngestaError("Idempotency-Key debe ser un UUID para esta carga.") from exc


def carga_resultado(record, operacion, model, *, repetida):
    if record.operacion != operacion:
        return error("clave_en_uso", "La clave ya corresponde a otra operación.", status=409)
    item = model.objects.filter(pk=record.objeto_id).first()
    if item is None:
        return error("resultado_retirado", "La clave corresponde a un registro que ya no está disponible.", status=409)
    if isinstance(item, Videos):
        location = reverse("api_video_detalle", args=[item.pk])
        state = getattr(getattr(item, "derechos", None), "estado", None)
    else:
        location = reverse("admin:app_recursometadato_change", args=[item.pk])
        state = item.estado
    response = JsonResponse({"id": item.pk, "estado": state, "repetida": repetida}, status=200 if repetida else 201)
    response.headers["Location"] = location
    return response


def guardar_carga(user, clave, operacion, item, fields, persistir):
    using = router.db_for_write(type(item))
    with ExitStack() as files, transaction.atomic(using=using):
        record, new = CargaIngesta.objects.using(using).get_or_create(
            usuario=user, clave=clave, defaults={"operacion": operacion},
        )
        if new:
            files.enter_context(store_video_uploads(item, fields=fields))
            persistir(using)
            record.objeto_id = item.pk
            record.save(update_fields=["objeto_id"], using=using)
            LogEntry.objects.log_actions(user_id=user.pk, queryset=[item], action_flag=ADDITION, change_message="Carga mediante API.")
    return carga_resultado(record, operacion, type(item), repetida=not new)


@api_access
@require_http_methods(["GET", "POST"])
def videos(request):
    if request.method == "GET":
        return listar_videos(request)
    return cargar_video(request)


def listar_videos(request):
    """Catálogo de videos con sus textos, reparto y etiquetas, en páginas de hasta 100."""
    user = request.ingest_user
    if not (user.has_perm("app.view_videos") or user.has_perm("app.change_videos")):
        return forbidden()
    try:
        per_page = min(max(int(request.GET.get("por_pagina", 50)), 1), 100)
    except ValueError:
        per_page = 50
    cast = Actor.objects.exclude(estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO)).order_by("pk")
    items = (
        Videos.objects.order_by("pk").select_related("estudio")
        .prefetch_related(Prefetch("actores", queryset=cast), "categorias", "posturas")
    )
    if request.GET.get("publicados") == "1":
        items = items.publicos().exclude(video="")
    page = Paginator(items, per_page).get_page(request.GET.get("pagina"))
    return JsonResponse({
        "resultados": [video_textos(video) for video in page],
        "total": page.paginator.count,
        "siguiente": page.next_page_number() if page.has_next() else None,
    })


def video_textos(video):
    studio = video.estudio if video.estudio_id and video.estudio.estado not in (
        EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO) else None
    return {
        "id": video.pk, "url": video.get_absolute_url(),
        "nombre": video.nombre, "descripcion": video.descripcion,
        "nombre_es": video.nombre_es, "descripcion_es": video.descripcion_es,
        "textos_originales": video.textos_originales or None,
        "actores": [{"id": actor.pk, "nombre": actor.nombre, "genero": actor.genero} for actor in video.actores.all()],
        "estudio": studio.nombre if studio else None,
        "categorias": [item.nombre for item in video.categorias.all()],
        "posturas": [item.nombre for item in video.posturas.all()],
        "duracion_segundos": video.duracion_segundos,
        "fecha_estreno": video.fecha_estreno.isoformat() if video.fecha_estreno else None,
    }


def leer_textos(request):
    if request.content_type != "application/json":
        raise EntradaIngestaError("Envía los textos como application/json.")
    if len(request.body) > MAX_TEXT_BYTES:
        raise EntradaIngestaError("El cuerpo debe ocupar como máximo 16 KiB.")
    try:
        data = json.loads(request.body)
    except (ValueError, RecursionError):
        raise EntradaIngestaError("El cuerpo debe ser un objeto JSON válido.") from None
    if not isinstance(data, dict) or not data or data.keys() - TEXT_FIELDS.keys():
        raise EntradaIngestaError(f"Envía al menos uno de estos campos: {', '.join(TEXT_FIELDS)}.")
    errors = {}
    for field, value in data.items():
        limit, blank = TEXT_FIELDS[field]
        if not isinstance(value, str):
            errors[field] = [{"message": "Debe ser texto.", "code": "invalid"}]
            continue
        value = data[field] = value.strip()
        if not value and not blank:
            errors[field] = [{"message": "No puede quedar vacío.", "code": "required"}]
        elif len(value) > limit:
            errors[field] = [{"message": f"Máximo {limit} caracteres.", "code": "max_length"}]
    return data, errors


def actualizar_textos(request, video_id):
    user = request.ingest_user
    if not user.has_perm("app.change_videos"):
        return forbidden()
    data, errors = leer_textos(request)
    if errors:
        return error("validacion", "Revisa los textos.", status=422, campos=errors)
    using = router.db_for_write(Videos)
    with transaction.atomic(using=using):
        video = Videos.objects.using(using).select_for_update().filter(pk=video_id).first()
        if video is None:
            return not_found()
        changed = [field for field, value in data.items() if getattr(video, field) != value]
        if changed:
            if not video.textos_originales:
                video.textos_originales = {"nombre": video.nombre, "descripcion": video.descripcion}
                changed.append("textos_originales")
            for field in changed:
                if field in data:
                    setattr(video, field, data[field])
            video.save(update_fields=changed, using=using)
            LogEntry.objects.log_actions(
                user_id=user.pk, queryset=[video], action_flag=CHANGE,
                change_message=f"Textos API: {', '.join(field for field in changed if field in data)}.",
            )
    return JsonResponse({**video_textos_basicos(video), "cambiados": [field for field in changed if field in data]})


def video_textos_basicos(video):
    return {
        "id": video.pk, "url": video.get_absolute_url(), "nombre": video.nombre, "descripcion": video.descripcion,
        "nombre_es": video.nombre_es, "descripcion_es": video.descripcion_es,
    }


def cargar_video(request):
    user = request.ingest_user
    if not user.has_perm("app.add_videos"):
        return forbidden()
    key = clave_ingesta(request)
    record = CargaIngesta.objects.filter(usuario=user, clave=key).first()
    if record:
        return carga_resultado(record, "video", Videos, repetida=True)
    if request.content_type != "multipart/form-data":
        return multipart_error()
    rechazar_archivos_extra(request, {"video", "miniatura"})
    data = leer_metadatos(request)
    markers_data = data.pop("marcadores", [])
    saltos = data.pop("saltos", [])
    if markers_data and not user.has_perm("app.add_marcadorvideo"):
        return forbidden()
    data.setdefault("es_premium", True)
    form = VideoUploadForm(datos_formulario(data), request.FILES)
    valid = form.is_valid()
    markers = preparar_marcadores(markers_data, form.instance, user) if markers_data else None
    if not valid or (markers is not None and not markers.is_valid()):
        return error("validacion", "Revisa los datos de la carga.", status=422, campos=upload_errors(form, markers=markers))
    video = form.save(commit=False)
    video.saltos = saltos
    return guardar_carga(user, key, "video", video, ("video", "miniatura"),
                         lambda using: guardar_video_cargado(form, markers, using=using))


@api_access
@require_http_methods(["GET", "PATCH"])
def video_detalle(request, video_id):
    if request.method == "PATCH":
        return actualizar_textos(request, video_id)
    user = request.ingest_user
    if not (user.has_perm("app.view_videos") or user.has_perm("app.change_videos")):
        return forbidden()
    video = Videos.objects.select_related("derechos").filter(pk=video_id).first()
    if video is None:
        return not_found()
    rights = getattr(video, "derechos", None)
    result = {
        "id": video.pk, "nombre": video.nombre, "duracion_segundos": video.duracion_segundos,
        "estado_derechos": rights.estado if rights else None, "vista_previa_disponible": bool(video.preview),
        "saltos": video.saltos,
        "publicado": Videos.objects.publicos().exclude(video="").filter(pk=video.pk).exists(),
    }
    if user.has_perm("app.view_marcadorvideo") or user.has_perm("app.change_marcadorvideo"):
        result["marcadores"] = list(video.marcadores.values("id", "titulo", "inicio", "fin", "estado")[:MAX_MARCADORES])
    if user.has_perm("app.view_actor") or user.has_perm("app.change_actor"):
        result["actores"] = actores_del_video(video)
    if user.has_perm("app.view_estudio") or user.has_perm("app.change_estudio"):
        result["estudio"] = estudio_del_video(video)
    return JsonResponse(result)


def estudio_del_video(video):
    studio = Estudio.objects.filter(pk=video.estudio_id).values("id", "nombre", "estado").first() if video.estudio_id else None
    if studio is None:
        return None
    has_logo = RecursoMetadato.objects.filter(
        estudio_id=studio["id"], tipo=RecursoMetadato.Tipo.LOGO, estado=EstadoRevision.APROBADO,
    ).exclude(archivo="").exclude(autorizacion="").exists()
    source = (
        ReferenciaMetadatos.objects.filter(estudio_id=studio["id"], proveedor=PROVEEDOR, tipo=ReferenciaMetadatos.Tipo.ESTUDIO)
        .order_by("-pk").values_list("identificador", flat=True).first()
    )
    return {**studio, "logo": has_logo, "theporndb_id": source}


def actores_del_video(video):
    actors = list(video.actores.order_by("pk").values("id", "nombre", "estado"))
    ids = [actor["id"] for actor in actors]
    with_portrait = set(
        RecursoMetadato.objects.filter(actor_id__in=ids, tipo=RecursoMetadato.Tipo.RETRATO, estado=EstadoRevision.APROBADO)
        .exclude(archivo="").exclude(autorizacion="").values_list("actor_id", flat=True)
    )
    sources = dict(
        ReferenciaMetadatos.objects.filter(actor_id__in=ids, proveedor=PROVEEDOR, tipo=ReferenciaMetadatos.Tipo.ACTOR)
        .order_by("-pk").values_list("actor_id", "identificador")
    )
    return [
        {**actor, "retrato": actor["id"] in with_portrait, "theporndb_id": sources.get(actor["id"])}
        for actor in actors
    ]


@api_access
@require_POST
def importar_theporndb_video(request, video_id):
    user = request.ingest_user
    if not user.has_perms(("app.change_videos", "app.change_referenciametadatos")):
        return forbidden()
    if request.content_type != "application/json":
        return error("tipo_no_admitido", "Envía los metadatos de ThePornDB como application/json.", status=415)
    body = request.body
    if len(body) > MAX_RESPONSE_BYTES:
        return error("carga_demasiado_grande", "La respuesta de ThePornDB supera el tamaño permitido.", status=413)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise EntradaIngestaError("El cuerpo debe ser un objeto JSON válido.") from None
    allowed_keys = {
        "escena_id", "respuesta", "marcadores", "completar_vacios", "aplicar", "auto_aprobar", "publicar",
        "referencia_derechos", "nombre", "descripcion",
    }
    if not isinstance(payload, dict) or payload.keys() - allowed_keys:
        raise EntradaIngestaError("El cuerpo contiene campos no admitidos.")
    scene_id = payload.get("escena_id")
    raw_response = payload.get("respuesta")
    extra_markers = payload.get("marcadores")
    complete = payload.get("completar_vacios", True)
    apply_changes = payload.get("aplicar", True)
    auto_approve = payload.get("auto_aprobar", False)
    publish = payload.get("publicar", False)
    rights_ref = payload.get("referencia_derechos", "")
    new_name = payload.get("nombre")
    new_description = payload.get("descripcion")
    if not isinstance(scene_id, str) or not isinstance(raw_response, dict):
        raise EntradaIngestaError("Envía escena_id (UUID) y respuesta (objeto JSON de ThePornDB).")
    if extra_markers is not None and not isinstance(extra_markers, list):
        raise EntradaIngestaError("marcadores debe ser una lista.")
    if not all(type(flag) is bool for flag in (complete, apply_changes, auto_approve, publish)):
        raise EntradaIngestaError("completar_vacios, aplicar, auto_aprobar y publicar deben ser booleanos.")
    if not isinstance(rights_ref, str) or len(rights_ref) > 240:
        raise EntradaIngestaError("referencia_derechos debe ser un texto de hasta 240 caracteres.")
    if new_name is not None and (not isinstance(new_name, str) or not new_name.strip() or len(new_name.strip()) > 100):
        raise EntradaIngestaError("nombre debe ser un texto no vacío de hasta 100 caracteres.")
    if new_description is not None and (
        not isinstance(new_description, str) or not new_description.strip() or len(new_description.strip()) > 1000
    ):
        raise EntradaIngestaError("descripcion debe ser un texto no vacío de hasta 1000 caracteres.")
    if publish and not user.has_perm("app.change_derechosvideo"):
        return forbidden()

    video = Videos.objects.filter(pk=video_id).first()
    if video is None:
        return not_found()
    try:
        scene_payload = raw_response
        if extra_markers is not None:
            scene_data = raw_response.get("data")
            if isinstance(scene_data, dict):
                scene_payload = {**raw_response, "data": {**scene_data, "markers": extra_markers}}
            else:
                scene_payload = {**raw_response, "markers": extra_markers}
        scene = parse_scene(scene_payload, source_id(scene_id))
    except ThePornDBError as exc:
        return error("validacion", str(exc), status=422)

    using = router.db_for_write(Videos)
    try:
        if apply_changes:
            with transaction.atomic(using=using):
                plan = plan_import(
                    scene, video.pk, video.nombre, lock=True, complete=complete, auto_approve=auto_approve
                )
                plan.apply()
                text_updates = []
                if new_name is not None or new_description is not None:
                    video.refresh_from_db(using=using)
                    if new_name is not None and video.nombre != new_name.strip():
                        video.nombre = new_name.strip()
                        text_updates.append("nombre")
                    if new_description is not None and video.descripcion != new_description.strip():
                        video.descripcion = new_description.strip()
                        text_updates.append("descripcion")
                    if text_updates:
                        video.save(update_fields=text_updates, using=using)
                if publish:
                    video.refresh_from_db(using=using)
                    reference_label = rights_ref.strip() or f"API ThePornDB · {scene['id']}"
                    DerechosVideo.objects.using(using).update_or_create(
                        video=video,
                        defaults={
                            "estado": EstadoRevision.APROBADO,
                            "distribucion": True,
                            "mayoria_edad": True,
                            "consentimiento": True,
                            "restricciones": "",
                            "referencia_privada": reference_label,
                        },
                    )
                    if video.fecha_publicacion is None:
                        video.fecha_publicacion = timezone.now()
                        video.save(update_fields=["fecha_publicacion"], using=using)
                if plan.records or plan.relations or publish or text_updates:
                    suffix = " Publicado." if publish else ""
                    LogEntry.objects.log_actions(
                        user_id=user.pk,
                        queryset=[video],
                        action_flag=CHANGE,
                        change_message=f"Importación API {scene['proveedor']}. {plan.summary()}{suffix}",
                    )
        else:
            plan = plan_import(
                scene, video.pk, video.nombre, lock=False, complete=complete, auto_approve=auto_approve
            )
    except CommandError as exc:
        return error("conflicto_metadatos", str(exc), status=409)

    added = sum(new for _, new, _ in plan.records)
    changed = len(plan.records) - added
    links = sum(len(items) for _, items in plan.relations)
    return JsonResponse({
        "video_id": video.pk,
        "escena_id": scene["id"],
        "aplicado": apply_changes,
        "auto_aprobado": auto_approve,
        "publicado": Videos.objects.publicos().exclude(video="").filter(pk=video.pk).exists(),
        "altas": added,
        "cambios": changed,
        "vinculos": links,
        "categorias": video.categorias.count(),
        "posturas": video.posturas.count(),
        "marcadores": video.marcadores.count(),
        "etiquetas_pendientes": plan.pending_labels,
        "coincidencias": sorted(plan.matches),
    })


class MiniaturaVideoIngestaForm(forms.Form):
    miniatura = forms.FileField()

    def clean_miniatura(self):
        return validate_thumbnail_upload(self.cleaned_data["miniatura"])


@api_access
@require_POST
def actualizar_miniatura_video(request, video_id):
    user = request.ingest_user
    if not user.has_perm("app.change_videos"):
        return forbidden()
    if request.content_type != "multipart/form-data":
        return multipart_error()
    rechazar_archivos_extra(request, {"miniatura"})
    video = Videos.objects.filter(pk=video_id).first()
    if video is None:
        return not_found()
    form = MiniaturaVideoIngestaForm(files=request.FILES)
    if not form.is_valid():
        return error("validacion", "Revisa la miniatura enviada.", status=422, campos=form.errors.get_json_data())

    old_storage = video.miniatura.storage if video.miniatura else None
    old_name = video.miniatura.name if video.miniatura else ""
    video.miniatura = form.cleaned_data["miniatura"]
    using = router.db_for_write(Videos)
    with store_video_uploads(video, fields=("miniatura",)), transaction.atomic(using=using):
        video.save(update_fields=["miniatura"], using=using)
        LogEntry.objects.log_actions(
            user_id=user.pk,
            queryset=[video],
            action_flag=CHANGE,
            change_message="Actualización de miniatura mediante API.",
        )
    if old_storage and old_name and old_name != video.miniatura.name:
        try:
            old_storage.delete(old_name)
        except Exception:
            logger.exception("No se pudo eliminar la miniatura anterior %s.", old_name)
    return JsonResponse({"video_id": video.pk, "miniatura": video.miniatura.name})


class FotoActorIngestaForm(forms.ModelForm):
    archivo = forms.FileField()
    tipo = forms.ChoiceField(choices=(("retrato", "Retrato"), ("galeria", "Galería")))

    class Meta:
        model = RecursoMetadato
        fields = ("archivo", "tipo", "autorizacion")

    def clean_archivo(self):
        return validate_thumbnail_upload(self.cleaned_data["archivo"])


class LogoEstudioIngestaForm(FotoActorIngestaForm):
    tipo = forms.ChoiceField(choices=(("logo", "Logotipo"),))


@api_access
@require_POST
def cargar_foto_actor(request, actor_id):
    user = request.ingest_user
    if not user.has_perms(("app.change_actor", "app.add_recursometadato")):
        return forbidden()
    actor = Actor.objects.exclude(estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO)).filter(pk=actor_id).first()
    if actor is None:
        return not_found()
    return cargar_recurso(request, f"actor-foto:{actor.pk}", {"actor": actor}, FotoActorIngestaForm, "retrato")


@api_access
@require_POST
def cargar_logo_estudio(request, estudio_id):
    user = request.ingest_user
    if not user.has_perms(("app.change_estudio", "app.add_recursometadato")):
        return forbidden()
    studio = Estudio.objects.exclude(estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO)).filter(pk=estudio_id).first()
    if studio is None:
        return not_found()
    return cargar_recurso(request, f"estudio-logo:{studio.pk}", {"estudio": studio}, LogoEstudioIngestaForm, "logo")


def cargar_recurso(request, operation, owner, form_class, default_type):
    """Guarda la imagen de un actor o un estudio; opcionalmente completa el recurso importado y lo aprueba."""
    user = request.ingest_user
    key = clave_ingesta(request)
    record = CargaIngesta.objects.filter(usuario=user, clave=key).first()
    if record:
        return carga_resultado(record, operation, RecursoMetadato, repetida=True)
    if request.content_type != "multipart/form-data":
        return multipart_error()
    rechazar_archivos_extra(request, {"archivo"})
    approve = request.POST.get("aprobar", "").strip().lower()
    if approve not in ("", "true", "false"):
        raise EntradaIngestaError("aprobar debe ser true o false.")
    approve = approve == "true"
    if approve and not user.has_perm("app.change_recursometadato"):
        return forbidden()
    raw_source = request.POST.get("url_origen", "").strip()
    source_url = https_url(raw_source)
    if raw_source and not source_url:
        raise EntradaIngestaError("url_origen debe ser una URL HTTPS válida de hasta 1000 caracteres.")
    data = {"tipo": request.POST.get("tipo", default_type), "autorizacion": request.POST.get("autorizacion", "")}
    # La imagen importada desde ThePornDB queda como referencia sin archivo: se completa en lugar de duplicarla.
    instance = (
        RecursoMetadato.objects.filter(**owner, tipo=data["tipo"], url_origen=source_url, archivo="")
        .exclude(estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO)).order_by("pk").first()
        if source_url else None
    ) or RecursoMetadato(**owner, url_origen=source_url)
    form = form_class(data, request.FILES, instance=instance)
    if not form.is_valid():
        return error("validacion", "Revisa la foto y sus datos.", status=422, campos=form.errors.get_json_data())
    photo = form.save(commit=False)
    if approve:
        if not photo.autorizacion.strip():
            return error("validacion", "Indica la referencia de autorización para aprobar la foto.", status=422,
                         campos={"autorizacion": [{"message": "Requerida para aprobar.", "code": "required"}]})
        photo.estado = EstadoRevision.APROBADO
    return guardar_carga(user, key, operation, photo, ("archivo",), lambda using: photo.save(using=using))


@api_access
@require_GET
def catalogo(request, tipo):
    model = CATALOGS.get(tipo)
    if model is None:
        return not_found()
    codename = model._meta.model_name
    user = request.ingest_user
    if not (user.has_perm(f"app.view_{codename}") or user.has_perm(f"app.change_{codename}")):
        return forbidden()
    items = model.objects.order_by("nombre", "pk")
    if model in (Actor, Estudio):
        items = items.exclude(estado__in=(EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO))
    if query := request.GET.get("q", "").strip()[:100]:
        items = items.filter(nombre__icontains=query)
    page = Paginator(items.values("id", "nombre"), 50).get_page(request.GET.get("pagina"))
    return JsonResponse({"resultados": list(page), "total": page.paginator.count,
                         "siguiente": page.next_page_number() if page.has_next() else None})
