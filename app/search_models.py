from django.contrib.postgres.search import SearchVectorField
from django.db import models


class IndiceBusqueda(models.Model):
    """Texto normalizado de cada video para el buscador público.

    Se reconstruye desde app.search_index; nunca se edita a mano. Los campos guardan
    minúsculas sin acentos ni signos, de modo que SQLite y PostgreSQL comparan lo mismo.
    """

    video = models.OneToOneField(
        "Videos", on_delete=models.CASCADE, primary_key=True, related_name="indice_busqueda",
    )
    titulo = models.TextField(blank=True, default="")
    personas = models.TextField(blank=True, default="")
    estudio = models.TextField(blank=True, default="")
    etiquetas = models.TextField(blank=True, default="")
    descripcion = models.TextField(blank=True, default="")
    # Todos los campos anteriores entre espacios: « titulo personas … ».
    documento = models.TextField(blank=True, default="")
    # Solo PostgreSQL lo llena; en SQLite queda nulo y se usa «documento».
    vector = SearchVectorField(null=True, editable=False)
    actualizado_en = models.DateTimeField(db_index=True)

    class Meta:
        verbose_name = "índice de búsqueda"
        verbose_name_plural = "índice de búsqueda"

    def __str__(self):
        return self.titulo
