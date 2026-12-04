from django.db import migrations


def archivar_titulos(apps, schema_editor):
    alias = schema_editor.connection.alias
    videos = apps.get_model("app", "Videos").objects.using(alias)
    referencias = apps.get_model("app", "ReferenciaMetadatos").objects.using(alias)
    titulos = videos.exclude(titulo_original__isnull=True).values_list("pk", "titulo_original")
    for video_id, titulo in titulos.iterator(chunk_size=500):
        referencias.create(
            proveedor="soplax", tipo="video", identificador=f"titulo-video-0015:{video_id}",
            video_id=video_id, estado="retirado", datos={"titulo_archivado": titulo},
        )


def restaurar_titulos(apps, schema_editor):
    alias = schema_editor.connection.alias
    videos = apps.get_model("app", "Videos").objects.using(alias)
    historial = apps.get_model("app", "ReferenciaMetadatos").objects.using(alias).filter(
        proveedor="soplax", tipo="video", estado="retirado", identificador__startswith="titulo-video-0015:",
    )
    for video_id, datos in historial.values_list("video_id", "datos").iterator(chunk_size=500):
        videos.filter(pk=video_id).update(titulo_original=datos["titulo_archivado"])
    historial.delete()


class Migration(migrations.Migration):
    dependencies = [("app", "0015_metadatos_estreno_video")]
    operations = [
        migrations.RunPython(archivar_titulos, restaurar_titulos),
        migrations.RemoveField(model_name="videos", name="titulo_original"),
    ]
