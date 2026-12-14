"""Índice de búsqueda: normalización, construcción, sincronización y catálogos en caché.

El índice (IndiceBusqueda) guarda por video el texto ya normalizado de título, intérpretes,
estudio, etiquetas y descripción. Las señales borran la fila de los videos afectados y la
reconstruyen al confirmar la transacción; el buscador reconstruye además, antes de consultar,
cualquier fila que falte. Así un cambio hecho por un camino sin señales (bulk_create, update)
solo deja el índice desactualizado hasta la próxima modificación o reconstrucción completa.
"""
import logging
import re
from bisect import bisect_left
from collections import Counter
from unicodedata import category, normalize

from django.contrib.postgres.search import SearchVector
from django.core.cache import cache
from django.db import DatabaseError, connection, transaction
from django.db.models import Count, Max, Prefetch, Q
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_delete
from django.utils import timezone

from .metadata_models import nombre_normalizado
from .models import (
    Actor, AliasActor, Categoria, DerechosVideo, EstadoRevision, Estudio, IndiceBusqueda, Postura, RecursoMetadato,
    ReferenciaMetadatos, Videos,
)


logger = logging.getLogger(__name__)

OCULTOS = (EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO)
CAMPOS_INDEXADOS = frozenset({"nombre", "descripcion", "nombre_es", "descripcion_es", "estudio", "estudio_id"})
CAMPOS_TEXTO = ("titulo", "personas", "estudio", "etiquetas", "descripcion", "documento")
LOTE = 200
REPARACION_MAXIMA = 200
CATALOGO_TTL = 10 * 60
CATALOGO_VERSION = 1

_PALABRA = re.compile(r"[^\W_]+")
_COMPUESTA = re.compile(r"[^\W_]+(?:[-'’.][^\W_]+)+")


# ---------------------------------------------------------------------------
# Normalización
# ---------------------------------------------------------------------------

def _plano(texto):
    texto = normalize("NFKD", str(texto or "").casefold())
    return "".join(char for char in texto if not category(char).startswith("M"))


def normalizar(texto):
    """Minúsculas, sin acentos ni signos: «El Río-Azul!» → «el rio azul»."""
    return " ".join(_PALABRA.findall(_plano(texto)))


def indexable(texto):
    """Como normalizar(), y además une las palabras compuestas: «K-Pop» → «k pop kpop»."""
    plano = _plano(texto)
    palabras = _PALABRA.findall(plano)
    palabras.extend("".join(_PALABRA.findall(compuesta)) for compuesta in _COMPUESTA.findall(plano))
    return " ".join(palabras)


def _unir(valores):
    vistos, salida = set(), []
    for valor in valores:
        texto = indexable(valor)
        if texto and texto not in vistos:
            vistos.add(texto)
            salida.append(texto)
    return " ".join(salida)


# ---------------------------------------------------------------------------
# Construcción
# ---------------------------------------------------------------------------

def _videos_para_indexar(ids):
    alias = AliasActor.objects.filter(estado=EstadoRevision.APROBADO).order_by("pk")
    reparto = Actor.objects.exclude(estado__in=OCULTOS).prefetch_related(
        Prefetch("alias_profesionales", queryset=alias, to_attr="alias_publicos"),
    )
    escenas = ReferenciaMetadatos.objects.filter(tipo=ReferenciaMetadatos.Tipo.VIDEO).exclude(estado__in=OCULTOS)
    return (
        Videos.objects.filter(pk__in=ids)
        .select_related("estudio__red", "estudio__superior")
        .prefetch_related(
            Prefetch("actores", queryset=reparto),
            "categorias",
            "posturas",
            Prefetch("referencias_metadatos", queryset=escenas.order_by("pk"), to_attr="escenas"),
        )
    )


def _nombres_etiquetas(videos):
    pedidas = {
        (escena.proveedor, str(etiqueta))
        for video in videos
        for escena in video.escenas
        for etiqueta in (escena.datos or {}).get("etiquetas") or ()
        if isinstance(etiqueta, (str, int))
    }
    if not pedidas:
        return {}
    filas = (
        ReferenciaMetadatos.objects.filter(
            tipo=ReferenciaMetadatos.Tipo.ETIQUETA,
            identificador__in={identificador for _, identificador in pedidas},
        )
        .exclude(estado__in=OCULTOS)
        .exclude(nombre="")
        .values_list("proveedor", "identificador", "nombre")
    )
    return {(proveedor, identificador): nombre for proveedor, identificador, nombre in filas}


def _estudios(estudio):
    if estudio is None or estudio.estado in OCULTOS:
        return []
    nombres = [estudio.nombre, estudio.nombre_corto]
    for superior in (estudio.red, estudio.superior):
        if superior is not None and superior.estado not in OCULTOS:
            nombres.append(superior.nombre)
    return nombres


def construir_fila(video, etiquetas_externas, ahora):
    # El título original sigue siendo buscable después de reescribirlo.
    titulos = [video.nombre, video.nombre_es, str((video.textos_originales or {}).get("nombre") or "")]
    personas, etiquetas = [], []
    for actor in video.actores.all():
        personas.append(actor.nombre)
        personas.extend(alias.nombre for alias in actor.alias_publicos)
    etiquetas.extend(item.nombre for item in video.categorias.all())
    etiquetas.extend(item.nombre for item in video.posturas.all())
    for escena in video.escenas:
        datos = escena.datos or {}
        titulos.append(datos.get("titulo_original") or "")
        for etiqueta in datos.get("etiquetas") or ():
            nombre = etiquetas_externas.get((escena.proveedor, str(etiqueta)))
            if nombre:
                etiquetas.append(nombre)
    campos = {
        "titulo": _unir(titulos),
        "personas": _unir(personas),
        "estudio": _unir(_estudios(video.estudio)),
        "etiquetas": _unir(etiquetas),
        "descripcion": normalizar(f"{video.descripcion}\n{video.descripcion_es}"),
    }
    # Un salto de línea entre campos impide que una frase empiece en uno y termine en otro.
    campos["documento"] = " " + " \n ".join(valor for valor in campos.values() if valor) + " "
    return IndiceBusqueda(video_id=video.pk, actualizado_en=ahora, **campos)


def reindexar(ids):
    """Reconstruye las filas de los videos indicados. Devuelve cuántas escribió."""
    ids = sorted({int(pk) for pk in ids if pk})
    escritas = 0
    for inicio in range(0, len(ids), LOTE):
        bloque = ids[inicio:inicio + LOTE]
        videos = list(_videos_para_indexar(bloque))
        if not videos:
            continue
        ahora = timezone.now()
        externas = _nombres_etiquetas(videos)
        filas = [construir_fila(video, externas, ahora) for video in videos]
        IndiceBusqueda.objects.bulk_create(
            filas, update_conflicts=True, unique_fields=["video"],
            update_fields=[*CAMPOS_TEXTO, "actualizado_en"],
        )
        if connection.vendor == "postgresql":
            IndiceBusqueda.objects.filter(video_id__in=[fila.video_id for fila in filas]).update(vector=(
                SearchVector("titulo", weight="A", config="simple")
                + SearchVector("personas", weight="A", config="simple")
                + SearchVector("estudio", weight="B", config="simple")
                + SearchVector("etiquetas", weight="C", config="simple")
                + SearchVector("descripcion", weight="D", config="simple")
            ))
        escritas += len(filas)
    return escritas


def reparar_faltantes(limite=REPARACION_MAXIMA):
    """Indexa los videos sin fila (creados por bulk_create o con el índice recién borrado)."""
    faltantes = list(
        Videos.objects.filter(indice_busqueda__isnull=True).order_by("-pk").values_list("pk", flat=True)[:limite]
    )
    if faltantes:
        reindexar(faltantes)
    return len(faltantes)


# ---------------------------------------------------------------------------
# Sincronización por señales
# ---------------------------------------------------------------------------

def _reconstruir_seguro(ids):
    try:
        reindexar(ids)
    except DatabaseError:
        # La fila sigue ausente y el buscador la reconstruye en la próxima consulta.
        logger.exception("No se pudo reconstruir el índice de búsqueda de %s video(s).", len(ids))


def invalidar(ids, using=None):
    ids = sorted({pk for pk in ids if pk})
    if not ids:
        return
    IndiceBusqueda.objects.using(using).filter(video_id__in=ids).delete()
    transaction.on_commit(lambda: _reconstruir_seguro(ids), using=using)


def _ids(queryset):
    return list(queryset.values_list("pk", flat=True))


def video_guardado(sender, instance, created=False, raw=False, update_fields=None, using=None, **kwargs):
    if raw:
        return
    if not created and update_fields is not None and not CAMPOS_INDEXADOS & set(update_fields):
        return
    invalidar([instance.pk], using)


def relacion_cambiada(sender, instance, action, reverse, pk_set, using=None, **kwargs):
    if isinstance(instance, Videos):
        if action in ("post_add", "post_remove", "post_clear"):
            invalidar([instance.pk], using)
    elif action in ("post_add", "post_remove"):
        invalidar(pk_set or (), using)
    elif action == "pre_clear":
        invalidar(_ids(instance.videos.all()), using)


def actor_cambiado(sender, instance, raw=False, using=None, **kwargs):
    if not raw and instance.pk:
        invalidar(_ids(Videos.objects.using(using).filter(actores=instance.pk)), using)


def alias_cambiado(sender, instance, raw=False, using=None, **kwargs):
    if not raw and instance.actor_id:
        invalidar(_ids(Videos.objects.using(using).filter(actores=instance.actor_id)), using)


def estudio_cambiado(sender, instance, raw=False, using=None, **kwargs):
    if not raw and instance.pk:
        afectados = Videos.objects.using(using).filter(
            Q(estudio=instance.pk) | Q(estudio__red=instance.pk) | Q(estudio__superior=instance.pk)
        )
        invalidar(_ids(afectados), using)


def etiqueta_cambiada(sender, instance, raw=False, using=None, **kwargs):
    if not raw and instance.pk:
        invalidar(_ids(instance.videos.using(using).all()), using)


def referencia_cambiada(sender, instance, raw=False, using=None, **kwargs):
    if not raw and instance.tipo == ReferenciaMetadatos.Tipo.VIDEO and instance.video_id:
        invalidar([instance.video_id], using)


def derechos_cambiados(sender, instance, raw=False, using=None, **kwargs):
    # El índice no depende de los derechos, pero sí los conteos públicos de los catálogos en caché.
    if not raw and instance.video_id:
        invalidar([instance.video_id], using)


def connect():
    conexiones = [
        (post_save, Videos, video_guardado),
        (post_save, Actor, actor_cambiado),
        (pre_delete, Actor, actor_cambiado),
        (post_save, AliasActor, alias_cambiado),
        (post_delete, AliasActor, alias_cambiado),
        (post_save, Estudio, estudio_cambiado),
        (pre_delete, Estudio, estudio_cambiado),
        (post_save, Categoria, etiqueta_cambiada),
        (pre_delete, Categoria, etiqueta_cambiada),
        (post_save, Postura, etiqueta_cambiada),
        (pre_delete, Postura, etiqueta_cambiada),
        (post_save, ReferenciaMetadatos, referencia_cambiada),
        (post_delete, ReferenciaMetadatos, referencia_cambiada),
        (post_save, DerechosVideo, derechos_cambiados),
        (post_delete, DerechosVideo, derechos_cambiados),
    ]
    for signal, model, handler in conexiones:
        signal.connect(handler, sender=model, dispatch_uid=f"buscador.{model.__name__}.{handler.__name__}.{id(signal)}")
    for through in (Videos.actores.through, Videos.categorias.through, Videos.posturas.through):
        m2m_changed.connect(relacion_cambiada, sender=through, dispatch_uid=f"buscador.m2m.{through.__name__}")


# ---------------------------------------------------------------------------
# Catálogos en caché: entidades públicas y vocabulario para corregir errores
# ---------------------------------------------------------------------------

def huella():
    """Cambia con cada alta, baja o reconstrucción del índice."""
    resumen = IndiceBusqueda.objects.aggregate(total=Count("pk"), ultimo=Max("actualizado_en"))
    ultimo = resumen["ultimo"].timestamp() if resumen["ultimo"] else 0
    return f"{resumen['total']}-{ultimo:.6f}"


def _cacheado(nombre, constructor, huella_actual):
    clave = f"buscador:{nombre}:v{CATALOGO_VERSION}:{huella_actual}"
    try:
        valor = cache.get(clave)
    except Exception:  # Redis caído: se calcula sin caché.
        logger.warning("Caché no disponible para el buscador.", exc_info=True)
        return constructor()
    if valor is None:
        valor = constructor()
        try:
            cache.set(clave, valor, CATALOGO_TTL)
        except Exception:
            logger.warning("No se pudo guardar el catálogo del buscador en caché.", exc_info=True)
    return valor


def _ids_publicos():
    return Videos.objects.publicos().exclude(video="").values("pk")


def _construir_entidades():
    publicos = _ids_publicos()
    por_actor = Counter(
        Videos.actores.through.objects.filter(videos_id__in=publicos).values_list("actor_id", flat=True)
    )
    por_categoria = Counter(
        Videos.categorias.through.objects.filter(videos_id__in=publicos).values_list("categoria_id", flat=True)
    )
    por_estudio = Counter()
    for estudio_id, red_id in Videos.objects.filter(pk__in=publicos, estudio__isnull=False).values_list(
        "estudio_id", "estudio__red_id",
    ):
        por_estudio[estudio_id] += 1
        if red_id and red_id != estudio_id:
            por_estudio[red_id] += 1

    alias = {}
    for actor_id, nombre in AliasActor.objects.filter(
        estado=EstadoRevision.APROBADO, actor_id__in=list(por_actor),
    ).order_by("pk").values_list("actor_id", "nombre"):
        alias.setdefault(actor_id, []).append(nombre)
    retratos = {}
    for actor_id, archivo in (
        RecursoMetadato.objects.filter(
            actor_id__in=list(por_actor), estado=EstadoRevision.APROBADO, tipo=RecursoMetadato.Tipo.RETRATO,
        )
        .exclude(archivo="").exclude(autorizacion="")
        .order_by("orden", "pk").values_list("actor_id", "archivo")
    ):
        retratos.setdefault(actor_id, archivo)

    def entrada(pk, nombre, total, otros=(), extra=""):
        nombres = [nombre, *otros]
        return {
            "id": pk, "nombre": nombre, "total": total, "extra": extra,
            "claves": sorted({clave for clave in map(nombre_normalizado, nombres) if clave}),
            "texto": _unir(nombres),
        }

    actores = [
        entrada(pk, nombre, por_actor[pk], alias.get(pk, ()), retratos.get(pk, ""))
        for pk, nombre in Actor.objects.filter(estado=EstadoRevision.APROBADO, pk__in=list(por_actor)).values_list("pk", "nombre")
    ]
    estudios = [
        entrada(pk, nombre, por_estudio[pk], [corto] if corto else ())
        for pk, nombre, corto in Estudio.objects.filter(estado=EstadoRevision.APROBADO, pk__in=list(por_estudio)).values_list(
            "pk", "nombre", "nombre_corto",
        )
    ]
    categorias = [
        entrada(pk, nombre, por_categoria[pk], extra=slug)
        for pk, nombre, slug in Categoria.objects.filter(pk__in=list(por_categoria)).values_list("pk", "nombre", "slug")
    ]
    orden = lambda item: (-item["total"], item["nombre"].casefold())  # noqa: E731
    return {
        "actores": sorted(actores, key=orden),
        "estudios": sorted(estudios, key=orden),
        "categorias": sorted(categorias, key=orden),
    }


def _construir_vocabulario():
    palabras = set()
    filas = IndiceBusqueda.objects.filter(video_id__in=_ids_publicos()).values_list(
        "titulo", "personas", "estudio", "etiquetas",
    )
    for fila in filas:
        for campo in fila:
            palabras.update(palabra for palabra in campo.split() if len(palabra) >= 3 and not palabra.isdigit())
    return sorted(palabras)


def entidades(huella_actual=None):
    return _cacheado("entidades", _construir_entidades, huella_actual or huella())


def vocabulario(huella_actual=None):
    return _cacheado("vocabulario", _construir_vocabulario, huella_actual or huella())


def es_conocida(palabras, termino):
    """True si alguna palabra del vocabulario empieza por el término."""
    posicion = bisect_left(palabras, termino)
    return posicion < len(palabras) and palabras[posicion].startswith(termino)
