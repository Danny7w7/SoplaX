"""Videos verticales: su categoría «Vertical» y su exclusión del destacado del inicio."""

from django.db.models import Exists, OuterRef, Q

from .models import Categoria


VERTICAL_NOMBRE = "Vertical"
VERTICAL_SLUG = "vertical"


def _filtro_categoria():
    return Q(slug=VERTICAL_SLUG) | Q(nombre__iexact=VERTICAL_NOMBRE)


def categoria_vertical(*, using="default", crear=False):
    """La categoría «Vertical»; la crea solo cuando se pide y aún no existe."""
    categoria = Categoria.objects.using(using).filter(_filtro_categoria()).order_by("pk").first()
    if categoria is None and crear:
        categoria = Categoria(nombre=VERTICAL_NOMBRE, slug=VERTICAL_SLUG)
        categoria.save(using=using)
    return categoria


def marcar_vertical(video, *, using="default"):
    """Agrega la categoría «Vertical». Quitarla queda en manos de quien edita el video."""
    video.categorias.add(categoria_vertical(using=using, crear=True))


def con_orientacion(videos):
    """Anota `es_vertical` en la misma consulta del catálogo, sin lecturas extra."""
    return videos.annotate(es_vertical=Exists(Categoria.objects.filter(_filtro_categoria(), videos=OuterRef("pk"))))


def primer_video_horizontal(videos):
    """El primer video anotado con `con_orientacion` que no es vertical, o None."""
    return next((video for video in videos if not video.es_vertical), None)
