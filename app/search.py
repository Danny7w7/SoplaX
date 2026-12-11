"""Buscador público: consulta, filtros, orden, correcciones y sugerencias.

En PostgreSQL usa búsqueda de texto completo con pesos (título e intérpretes > estudio >
etiquetas > descripción), prefijos y similitud por trigramas. En SQLite (desarrollo y
pruebas) compara el mismo texto normalizado con LIKE y un puntaje equivalente.
"""
import difflib
import re
from dataclasses import dataclass, field
from hashlib import sha256

from django.contrib.postgres.lookups import TrigramWordSimilar
from django.contrib.postgres.search import SearchQuery, SearchRank, TrigramWordSimilarity
from django.core.cache import cache
from django.db import connection
from django.db.models import Case, Count, F, FloatField, IntegerField, Q, TextField, Value, When
from django.db.models.functions import Cast, Coalesce, Concat, Greatest, Ln

from .metadata_models import nombre_normalizado
from .models import Actor, Categoria, EstadoRevision, Estudio, RecursoMetadato, Videos
from .reproducciones import con_reproducciones, ordenar_mas_recientes, ordenar_por_popularidad
from .search_index import entidades, es_conocida, huella, normalizar, reparar_faltantes, vocabulario
from .templatetags.soplax import duracion_video


MAX_CONSULTA = 100
MAX_CLAUSULAS = 8
DURACIONES = {
    "short": (None, 10 * 60),
    "medium": (10 * 60, 20 * 60),
    "long": (20 * 60, None),
}
ORDENES = ("relevance", "newest", "popular", "longest")
FACETAS = 10
_TOKEN = re.compile(r'(-?)"([^"]*)"?|(-?)([^\s"]+)')


# ---------------------------------------------------------------------------
# Consulta
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Clausula:
    palabras: tuple
    negada: bool = False

    @property
    def texto(self):
        return " ".join(self.palabras)


@dataclass(frozen=True)
class Consulta:
    original: str
    clausulas: tuple

    @property
    def positivas(self):
        return [clausula for clausula in self.clausulas if not clausula.negada]

    @property
    def normalizada(self):
        return " ".join(clausula.texto for clausula in self.positivas)

    def __bool__(self):
        return bool(self.positivas)


def analizar(texto):
    """Convierte el texto del visitante en cláusulas: palabras, «frases exactas» y -exclusiones."""
    texto = (texto or "").strip()[:MAX_CONSULTA]
    clausulas = []
    for coincidencia in _TOKEN.finditer(texto):
        if coincidencia.group(2) is not None:
            negada, fragmento = coincidencia.group(1), coincidencia.group(2)
        else:
            negada, fragmento = coincidencia.group(3), coincidencia.group(4)
        # «k-pop» o una frase entre comillas producen varias palabras que deben ir seguidas.
        palabras = tuple(normalizar(fragmento).split())
        if palabras:
            clausulas.append(Clausula(palabras, bool(negada)))
    positivas = [clausula for clausula in clausulas if not clausula.negada]
    # Una letra suelta («a», «x») no aporta si hay otras palabras.
    if any(len(clausula.texto) > 1 for clausula in positivas):
        clausulas = [
            clausula for clausula in clausulas
            if clausula.negada or len(clausula.palabras) > 1 or len(clausula.texto) > 1
        ]
    return Consulta(texto, tuple(clausulas[:MAX_CLAUSULAS]))


def _es_postgres():
    return connection.vendor == "postgresql"


def _tsquery(clausula):
    partes = list(clausula.palabras)
    if len(partes[-1]) >= 3:
        partes[-1] += ":*"
    consulta = " <-> ".join(partes)
    if len(partes) > 1:
        consulta = f"({consulta})"
    return f"!{consulta}" if clausula.negada else consulta


def _filtro_texto(consulta):
    """Q que exige todas las cláusulas positivas y excluye las negadas."""
    if _es_postgres():
        tsquery = " & ".join(_tsquery(clausula) for clausula in consulta.clausulas)
        return Q(indice_busqueda__vector=SearchQuery(tsquery, search_type="raw", config="simple"))
    filtro = Q()
    for clausula in consulta.clausulas:
        # El documento empieza con un espacio: « palabra» solo coincide al inicio de una palabra.
        condicion = Q(indice_busqueda__documento__contains=f" {clausula.texto}")
        filtro &= ~condicion if clausula.negada else condicion
    return filtro


def _con_relevancia(videos, consulta):
    texto = consulta.normalizada
    if _es_postgres():
        tsquery = " & ".join(_tsquery(clausula) for clausula in consulta.positivas)
        vistas = Cast(Greatest(F("reproducciones") + F("visitas"), Value(0)), FloatField())
        return videos.annotate(relevancia=(
            SearchRank(
                F("indice_busqueda__vector"), SearchQuery(tsquery, search_type="raw", config="simple"),
                weights=[0.1, 0.2, 0.4, 1.0],
            )
            + TrigramWordSimilarity(texto, "indice_busqueda__personas") * Value(0.5)
            + TrigramWordSimilarity(texto, "indice_busqueda__titulo") * Value(0.3)
            + Ln(vistas + Value(1.0)) * Value(0.02)
        ))
    puntos = Value(0)
    for indice, clausula in enumerate(consulta.positivas):
        patron = f" {clausula.texto}"
        puntos = puntos + Case(
            When(**{f"_titulo_{indice}__contains": patron}, then=Value(8)),
            When(**{f"_personas_{indice}__contains": patron}, then=Value(8)),
            When(**{f"_estudio_{indice}__contains": patron}, then=Value(4)),
            When(**{f"_etiquetas_{indice}__contains": patron}, then=Value(2)),
            default=Value(1),
            output_field=IntegerField(),
        )
        videos = videos.alias(**{
            f"_{campo}_{indice}": Concat(Value(" "), f"indice_busqueda__{campo}", output_field=TextField())
            for campo in ("titulo", "personas", "estudio", "etiquetas")
        })
    return videos.annotate(relevancia=puntos)


def _admite_aproximada(consulta):
    # Quien escribe «"frase exacta"» pide exactitud: no se le ofrecen parecidos.
    return _es_postgres() and bool(consulta) and '"' not in consulta.original


def _similares(videos, consulta):
    """Último recurso en PostgreSQL: coincidencia aproximada por trigramas."""
    texto = consulta.normalizada
    # «documento %> texto» usa el índice GIN de trigramas y el umbral pg_trgm.word_similarity_threshold.
    return (
        videos.filter(TrigramWordSimilar(F("indice_busqueda__documento"), Value(texto)))
        .annotate(relevancia=TrigramWordSimilarity(texto, "indice_busqueda__documento"))
    )


# ---------------------------------------------------------------------------
# Correcciones
# ---------------------------------------------------------------------------

def corregir(consulta, huella_actual=None):
    """Sustituye las palabras desconocidas por la más parecida del catálogo, o devuelve None."""
    if not consulta:
        return None
    palabras = vocabulario(huella_actual)
    if not palabras:
        return None
    cambio = False
    clausulas = []
    for clausula in consulta.clausulas:
        nuevas = []
        for palabra in clausula.palabras:
            sustituta = palabra
            if not clausula.negada and len(palabra) >= 4 and not palabra.isdigit() and not es_conocida(palabras, palabra):
                candidatas = [item for item in palabras if abs(len(item) - len(palabra)) <= 2]
                parecidas = difflib.get_close_matches(palabra, candidatas, n=1, cutoff=0.8)
                if parecidas:
                    sustituta = parecidas[0]
                    cambio = True
            nuevas.append(sustituta)
        clausulas.append(Clausula(tuple(nuevas), clausula.negada))
    if not cambio:
        return None
    original = " ".join(
        ("-" if clausula.negada else "") + (f'"{clausula.texto}"' if len(clausula.palabras) > 1 else clausula.texto)
        for clausula in clausulas
    )
    return Consulta(original, tuple(clausulas))


# ---------------------------------------------------------------------------
# Filtros y orden
# ---------------------------------------------------------------------------

def _entero(valor):
    try:
        numero = int(str(valor).strip())
    except (TypeError, ValueError):
        return None
    return numero if 0 < numero < 2**63 else None


@dataclass(frozen=True)
class Filtros:
    studio: int = None
    performer: int = None
    category: str = ""
    duration: str = ""

    @classmethod
    def desde(cls, datos):
        categoria = str(datos.get("category", "")).strip()[:120]
        duracion = str(datos.get("duration", "")).strip()
        return cls(
            studio=_entero(datos.get("studio")),
            performer=_entero(datos.get("performer")),
            category=categoria if re.fullmatch(r"[-\w]+", categoria) else "",
            duration=duracion if duracion in DURACIONES else "",
        )

    def __bool__(self):
        return bool(self.studio or self.performer or self.category or self.duration)

    def parametros(self):
        valores = {"studio": self.studio, "performer": self.performer, "category": self.category, "duration": self.duration}
        return {clave: valor for clave, valor in valores.items() if valor}

    def aplicar(self, videos):
        if self.studio:
            videos = videos.filter(Q(estudio_id=self.studio) | Q(estudio__red_id=self.studio))
        if self.performer:
            videos = videos.filter(actores=self.performer)
        if self.category:
            videos = videos.filter(categorias__slug=self.category)
        if self.duration:
            minimo, maximo = DURACIONES[self.duration]
            videos = videos.alias(_duracion=Coalesce("duracion_segundos", "duracion_original_segundos"))
            if minimo is not None:
                videos = videos.filter(_duracion__gte=minimo)
            if maximo is not None:
                videos = videos.filter(_duracion__lt=maximo)
        return videos


def ordenar(videos, orden, *, con_texto):
    if orden == "popular":
        return ordenar_por_popularidad(videos)
    if orden == "longest":
        duracion = Coalesce("duracion_segundos", "duracion_original_segundos")
        return videos.order_by(duracion.desc(nulls_last=True), "-pk")
    if orden == "relevance" and con_texto:
        return videos.order_by("-relevancia", "-pk")
    return ordenar_mas_recientes(videos)


def orden_valido(valor, *, con_texto):
    valor = str(valor or "").strip()
    if valor in ORDENES and (valor != "relevance" or con_texto):
        return valor
    return "relevance" if con_texto else "newest"


# ---------------------------------------------------------------------------
# Búsqueda completa
# ---------------------------------------------------------------------------

@dataclass
class Resultado:
    consulta: Consulta
    filtros: Filtros
    orden: str
    videos: object
    coincidencias: object
    # Consulta que produjo los resultados cuando la original no encontró nada.
    corregida: Consulta = None
    # Sugerencia «¿Quisiste decir…?» cuando la original sí encontró algo.
    sugerida: Consulta = None
    aproximada: bool = False
    huella: str = ""
    extras: dict = field(default_factory=dict)

    @property
    def efectiva(self):
        return self.corregida or self.consulta


def _base():
    return Videos.objects.publicos().exclude(video="")


def _coincidencias(consulta, filtros):
    videos = filtros.aplicar(_base())
    if consulta.clausulas:
        return videos.filter(_filtro_texto(consulta))
    # Escribió algo, pero solo signos: no hay nada que buscar.
    return videos.none() if consulta.original else videos


def buscar(texto, filtros=None, orden=""):
    reparar_faltantes()
    consulta = analizar(texto)
    filtros = filtros or Filtros()
    huella_actual = huella()
    coincidencias = _coincidencias(consulta, filtros)
    corregida = sugerida = None
    aproximada = False
    if consulta:
        if not coincidencias.exists():
            alternativa = corregir(consulta, huella_actual)
            if alternativa is not None:
                candidatas = _coincidencias(alternativa, filtros)
                if candidatas.exists():
                    corregida, coincidencias = alternativa, candidatas
            if corregida is None and _admite_aproximada(consulta):
                parecidas = _similares(filtros.aplicar(_base()), consulta)
                if parecidas.exists():
                    aproximada = True
                    coincidencias = parecidas
        else:
            sugerida = corregir(consulta, huella_actual)
    efectiva = corregida or consulta
    orden = orden_valido(orden, con_texto=bool(efectiva))
    videos = con_reproducciones(coincidencias)
    if efectiva and not aproximada:
        videos = _con_relevancia(videos, efectiva)
    videos = ordenar(videos, orden, con_texto=bool(efectiva))
    return Resultado(
        consulta=consulta, filtros=filtros, orden=orden, videos=videos, coincidencias=coincidencias,
        corregida=corregida, sugerida=sugerida, aproximada=aproximada, huella=huella_actual,
    )


# ---------------------------------------------------------------------------
# Facetas y entidades
# ---------------------------------------------------------------------------

def facetas(resultado, elegidos):
    """Estudios, intérpretes y categorías más frecuentes entre los resultados.

    «elegidos» es el resultado de etiquetas_filtros() para los filtros activos.
    """
    ids = resultado.coincidencias.order_by().values("pk")
    estudios = list(
        Videos.objects.filter(pk__in=ids, estudio__estado=EstadoRevision.APROBADO)
        .values("estudio_id", "estudio__nombre").annotate(total=Count("pk"))
        .order_by("-total", "estudio__nombre")[:FACETAS]
    )
    actores = list(
        Videos.actores.through.objects.filter(videos_id__in=ids, actor__estado=EstadoRevision.APROBADO)
        .values("actor_id", "actor__nombre").annotate(total=Count("videos_id"))
        .order_by("-total", "actor__nombre")[:FACETAS]
    )
    categorias = list(
        Videos.categorias.through.objects.filter(videos_id__in=ids)
        .values("categoria__slug", "categoria__nombre").annotate(total=Count("videos_id"))
        .order_by("-total", "categoria__nombre")[:FACETAS]
    )
    opciones = {
        "studio": [(str(item["estudio_id"]), item["estudio__nombre"], item["total"]) for item in estudios],
        "performer": [(str(item["actor_id"]), item["actor__nombre"], item["total"]) for item in actores],
        "category": [(item["categoria__slug"], item["categoria__nombre"], item["total"]) for item in categorias],
    }
    # Lo elegido sigue disponible aunque ya no esté entre los más frecuentes.
    for clave, nombre in elegidos.items():
        if clave in opciones:
            valor = str(getattr(resultado.filtros, clave))
            if all(opcion[0] != valor for opcion in opciones[clave]):
                opciones[clave].insert(0, (valor, nombre, None))
    return opciones


def etiquetas_filtros(filtros):
    """Nombre visible de cada filtro elegido; omite los que ya no existen."""
    nombres = {}
    if filtros.studio:
        nombre = Estudio.objects.filter(pk=filtros.studio, estado=EstadoRevision.APROBADO).values_list("nombre", flat=True).first()
        if nombre:
            nombres["studio"] = nombre
    if filtros.performer:
        nombre = Actor.objects.filter(pk=filtros.performer, estado=EstadoRevision.APROBADO).values_list("nombre", flat=True).first()
        if nombre:
            nombres["performer"] = nombre
    if filtros.category:
        nombre = Categoria.objects.filter(slug=filtros.category).values_list("nombre", flat=True).first()
        if nombre:
            nombres["category"] = nombre
    return nombres


TIPOS_ENTIDAD = (("actores", "performer"), ("estudios", "studio"), ("categorias", "category"))


def _url_entidad(tipo, item):
    if tipo == "performer":
        return Actor(pk=item["id"], nombre=item["nombre"]).get_absolute_url()
    if tipo == "studio":
        return Estudio(pk=item["id"], nombre=item["nombre"]).get_absolute_url()
    return Categoria(pk=item["id"], nombre=item["nombre"], slug=item["extra"]).get_absolute_url()


def con_url(tipo, item):
    return {**item, "tipo": tipo, "url": _url_entidad(tipo, item)}


def entidad_destacada(consulta, huella_actual=None):
    """Intérprete, estudio o categoría cuyo nombre (o alias) coincide con toda la consulta."""
    clave = nombre_normalizado(consulta.normalizada) if consulta else ""
    if len(clave) < 3:
        return None
    catalogo = entidades(huella_actual)
    for grupo, tipo in TIPOS_ENTIDAD:
        for item in catalogo[grupo]:
            if clave in item["claves"]:
                return {**item, "tipo": tipo, "url": _url_entidad(tipo, item)}
    return None


def _puntaje_entidad(item, palabras, clave):
    texto = f" {item['texto']} "
    if not all(f" {palabra}" in texto for palabra in palabras):
        return 0
    if clave in item["claves"]:
        return 3
    return 2 if any(nombre.startswith(clave) for nombre in item["claves"]) else 1


def entidades_sugeridas(consulta, huella_actual=None, limites=None):
    limites = limites or {"performer": 4, "studio": 3, "category": 4}
    palabras = consulta.normalizada.split() if consulta else []
    clave = "".join(palabras)
    sugeridas = {tipo: [] for _, tipo in TIPOS_ENTIDAD}
    if not palabras:
        return sugeridas
    catalogo = entidades(huella_actual)
    for grupo, tipo in TIPOS_ENTIDAD:
        puntuadas = [
            (puntaje, item) for item in catalogo[grupo]
            if (puntaje := _puntaje_entidad(item, palabras, clave))
        ]
        # El catálogo ya viene ordenado por número de videos: sorted() conserva ese orden en los empates.
        puntuadas.sort(key=lambda par: -par[0])
        sugeridas[tipo] = [
            {**item, "tipo": tipo, "url": _url_entidad(tipo, item)} for _, item in puntuadas[:limites[tipo]]
        ]
    return sugeridas


def url_retrato(nombre):
    return RecursoMetadato._meta.get_field("archivo").storage.url(nombre) if nombre else ""


def imagenes_entidades(items, *, sfw):
    """URL de la miniatura de cada entidad: {(tipo, id): url}.

    Retratos de intérpretes y portadas de categorías son contenido explícito y se omiten con SFW;
    el logo de un estudio no lo es y se muestra siempre, igual que en el directorio de estudios.
    """
    from .category_covers import category_cover_urls
    from .hubs import studio_logos

    por_tipo = {}
    for item in items:
        por_tipo.setdefault(item["tipo"], []).append(item)
    imagenes = {}
    if not sfw:
        for item in por_tipo.get("performer", ()):
            if item["extra"]:
                imagenes[("performer", item["id"])] = url_retrato(item["extra"])
        categorias = Categoria.objects.filter(pk__in=[item["id"] for item in por_tipo.get("category", ())])
        for pk, url in category_cover_urls(categorias).items():
            imagenes[("category", pk)] = url
    if por_tipo.get("studio"):
        for pk, logo in studio_logos([item["id"] for item in por_tipo["studio"]]).items():
            imagenes[("studio", pk)] = logo.url
    return imagenes


# ---------------------------------------------------------------------------
# Autocompletado
# ---------------------------------------------------------------------------

SUGERENCIAS_VIDEOS = 5
SUGERENCIAS_TTL = 60


def _mejores_videos(consulta, limite):
    videos = _con_relevancia(con_reproducciones(_coincidencias(consulta, Filtros())), consulta)
    return list(ordenar(videos, "relevance", con_texto=True)[:limite])


def _sugerencias(consulta, *, sfw, huella_actual):
    videos = _mejores_videos(consulta, SUGERENCIAS_VIDEOS)
    corregida = None
    if not videos:
        alternativa = corregir(consulta, huella_actual)
        if alternativa is not None:
            videos = _mejores_videos(alternativa, SUGERENCIAS_VIDEOS)
            corregida = alternativa if videos else None
    if not videos and _admite_aproximada(consulta):
        parecidas = _similares(con_reproducciones(_base()), consulta)
        videos = list(parecidas.order_by("-relevancia", "-pk")[:SUGERENCIAS_VIDEOS])
    grupos = entidades_sugeridas(corregida or consulta, huella_actual)
    imagenes = imagenes_entidades([item for grupo in grupos.values() for item in grupo], sfw=sfw)

    def entidad(item):
        return {
            "name": item["nombre"], "url": item["url"], "count": item["total"],
            "image": imagenes.get((item["tipo"], item["id"]), ""),
        }

    return {
        "videos": [
            {
                "title": video.nombre,
                "url": video.get_absolute_url(),
                "thumbnail": "" if sfw or not video.miniatura else video.miniatura.url,
                "duration": duracion_video(video.duracion_segundos) if video.duracion_segundos else "",
            }
            for video in videos
        ],
        "performers": [entidad(item) for item in grupos["performer"]],
        "studios": [entidad(item) for item in grupos["studio"]],
        "categories": [entidad(item) for item in grupos["category"]],
        "correction": corregida.original if corregida else "",
    }


def sugerencias(texto, *, sfw, idioma):
    """Videos, intérpretes, estudios y categorías para el desplegable del buscador."""
    consulta = analizar(texto)
    vacio = {"videos": [], "performers": [], "studios": [], "categories": [], "correction": ""}
    if len(consulta.normalizada) < 2:
        return vacio
    reparar_faltantes()
    huella_actual = huella()
    resumen = sha256(consulta.original.casefold().encode()).hexdigest()[:32]
    clave = f"buscador:sugerencias:v2:{huella_actual}:{idioma}:{int(bool(sfw))}:{resumen}"
    try:
        guardadas = cache.get(clave)
    except Exception:
        guardadas = None
    if guardadas is not None:
        return guardadas
    datos = _sugerencias(consulta, sfw=sfw, huella_actual=huella_actual)
    try:
        cache.set(clave, datos, SUGERENCIAS_TTL)
    except Exception:
        pass
    return datos
