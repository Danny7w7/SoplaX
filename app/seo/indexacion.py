"""Umbral de indexación común para los hubs de categoría, actor y estudio.

Un hub es indexable desde ``SEO_HUB_MIN_INDEXABLE_VIDEOS`` videos públicos, o desde
``SEO_HUB_MIN_VIDEOS_CON_TEXTO`` si tiene texto propio de al menos ``SEO_HUB_TEXTO_PROPIO_MIN``
caracteres. Por debajo lleva ``noindex, follow`` y queda fuera del sitemap y de IndexNow.
Las categorías de ``SEO_CATEGORIAS_NO_INDEXABLES`` nunca se indexan ni se destacan.
"""
from django.conf import settings
from django.db.models import Count, Q
from django.db.models.functions import Length, Trim

ROBOTS_NO_INDEXABLE = "noindex, follow"


def minimo_videos():
    return getattr(settings, "SEO_HUB_MIN_INDEXABLE_VIDEOS", 3)


def minimo_videos_con_texto():
    return min(getattr(settings, "SEO_HUB_MIN_VIDEOS_CON_TEXTO", 2), minimo_videos())


def minimo_texto():
    return getattr(settings, "SEO_HUB_TEXTO_PROPIO_MIN", 300)


def categorias_excluidas():
    return frozenset(getattr(settings, "SEO_CATEGORIAS_NO_INDEXABLES", ()))


def tiene_texto_propio(texto):
    return len((texto or "").strip()) >= minimo_texto()


def es_indexable(total_videos, texto="", *, slug_categoria=None):
    if slug_categoria is not None and slug_categoria in categorias_excluidas():
        return False
    if total_videos >= minimo_videos():
        return True
    return total_videos >= minimo_videos_con_texto() and tiene_texto_propio(texto)


def robots(total_videos, texto="", *, slug_categoria=None):
    return "" if es_indexable(total_videos, texto, slug_categoria=slug_categoria) else ROBOTS_NO_INDEXABLE


def filtrar_indexables(queryset, campo_texto, relation_filter):
    """Anota ``video_count`` y deja solo los registros que cumplen el umbral."""
    queryset = queryset.annotate(
        video_count=Count("videos", filter=relation_filter, distinct=True),
        largo_texto=Length(Trim(campo_texto)),
    ).filter(
        Q(video_count__gte=minimo_videos())
        | Q(video_count__gte=minimo_videos_con_texto(), largo_texto__gte=minimo_texto())
    )
    if queryset.model._meta.model_name == "categoria":
        queryset = queryset.exclude(slug__in=categorias_excluidas())
    return queryset
