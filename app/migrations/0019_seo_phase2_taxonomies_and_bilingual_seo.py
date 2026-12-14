from django.db import migrations, models
from django.utils.text import slugify


def _populate_slugs(model, fallback):
    taken = set()
    to_update = []
    max_length = 120
    for item in model.objects.order_by("pk").iterator():
        base = slugify((item.nombre or "").replace("_", "-"))[:max_length].strip("-") or fallback
        candidate = base
        suffix = 2
        while candidate in taken:
            tail = f"-{suffix}"
            candidate = f"{base[: max_length - len(tail)].rstrip('-') or fallback}{tail}"
            suffix += 1
        taken.add(candidate)
        if item.slug != candidate:
            item.slug = candidate
            to_update.append(item)
    if to_update:
        model.objects.bulk_update(to_update, ["slug"], batch_size=250)


def backfill_taxonomy_slugs(apps, schema_editor):
    _populate_slugs(apps.get_model("app", "Categoria"), "category")
    _populate_slugs(apps.get_model("app", "Postura"), "position")


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0018_seo_default_language_en"),
    ]

    operations = [
        migrations.AddField(
            model_name="categoria",
            name="descripcion",
            field=models.TextField(blank=True, default="", max_length=1000, verbose_name="descripción"),
        ),
        migrations.AddField(
            model_name="categoria",
            name="slug",
            field=models.SlugField(blank=True, default="", max_length=120, db_index=False),
        ),
        migrations.AddField(
            model_name="postura",
            name="slug",
            field=models.SlugField(blank=True, default="", max_length=120, db_index=False),
        ),
        migrations.RunPython(backfill_taxonomy_slugs, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="categoria",
            name="slug",
            field=models.SlugField(blank=True, max_length=120, unique=True),
        ),
        migrations.AlterField(
            model_name="postura",
            name="slug",
            field=models.SlugField(blank=True, max_length=120, unique=True),
        ),
        migrations.AddField(
            model_name="seooverride",
            name="description_es",
            field=models.TextField(blank=True, default="", max_length=2000, verbose_name="Descripción (ES)"),
        ),
        migrations.AddField(
            model_name="seooverride",
            name="og_description_es",
            field=models.TextField(blank=True, default="", max_length=2000, verbose_name="Descripción Open Graph (ES)"),
        ),
        migrations.AddField(
            model_name="seooverride",
            name="og_title_es",
            field=models.CharField(blank=True, default="", max_length=512, verbose_name="Título Open Graph (ES)"),
        ),
        migrations.AddField(
            model_name="seooverride",
            name="title_es",
            field=models.CharField(blank=True, default="", max_length=512, verbose_name="Título (ES)"),
        ),
        migrations.AddField(
            model_name="seooverride",
            name="twitter_description_es",
            field=models.TextField(blank=True, default="", max_length=2000, verbose_name="Descripción Twitter Card (ES)"),
        ),
        migrations.AddField(
            model_name="seooverride",
            name="twitter_title_es",
            field=models.CharField(blank=True, default="", max_length=512, verbose_name="Título Twitter Card (ES)"),
        ),
        migrations.AddField(
            model_name="seosettings",
            name="description_es",
            field=models.TextField(blank=True, default="", max_length=2000, verbose_name="Descripción (ES)"),
        ),
        migrations.AddField(
            model_name="seosettings",
            name="description_template_es",
            field=models.TextField(blank=True, default="", max_length=2000, verbose_name="Plantilla global de descripción (ES)"),
        ),
        migrations.AddField(
            model_name="seosettings",
            name="og_description_es",
            field=models.TextField(blank=True, default="", max_length=2000, verbose_name="Descripción Open Graph (ES)"),
        ),
        migrations.AddField(
            model_name="seosettings",
            name="og_title_es",
            field=models.CharField(blank=True, default="", max_length=512, verbose_name="Título Open Graph (ES)"),
        ),
        migrations.AddField(
            model_name="seosettings",
            name="title_es",
            field=models.CharField(blank=True, default="", max_length=512, verbose_name="Título (ES)"),
        ),
        migrations.AddField(
            model_name="seosettings",
            name="title_template_es",
            field=models.CharField(blank=True, default="", max_length=512, verbose_name="Plantilla global de título (ES)"),
        ),
        migrations.AddField(
            model_name="seosettings",
            name="twitter_description_es",
            field=models.TextField(blank=True, default="", max_length=2000, verbose_name="Descripción Twitter Card (ES)"),
        ),
        migrations.AddField(
            model_name="seosettings",
            name="twitter_title_es",
            field=models.CharField(blank=True, default="", max_length=512, verbose_name="Título Twitter Card (ES)"),
        ),
        migrations.AddField(
            model_name="seotemplate",
            name="description_es",
            field=models.TextField(blank=True, default="", max_length=2000, verbose_name="Descripción (ES)"),
        ),
        migrations.AddField(
            model_name="seotemplate",
            name="og_description_es",
            field=models.TextField(blank=True, default="", max_length=2000, verbose_name="Descripción Open Graph (ES)"),
        ),
        migrations.AddField(
            model_name="seotemplate",
            name="og_title_es",
            field=models.CharField(blank=True, default="", max_length=512, verbose_name="Título Open Graph (ES)"),
        ),
        migrations.AddField(
            model_name="seotemplate",
            name="title_es",
            field=models.CharField(blank=True, default="", max_length=512, verbose_name="Título (ES)"),
        ),
        migrations.AddField(
            model_name="seotemplate",
            name="twitter_description_es",
            field=models.TextField(blank=True, default="", max_length=2000, verbose_name="Descripción Twitter Card (ES)"),
        ),
        migrations.AddField(
            model_name="seotemplate",
            name="twitter_title_es",
            field=models.CharField(blank=True, default="", max_length=512, verbose_name="Título Twitter Card (ES)"),
        ),
        migrations.AlterField(
            model_name="seooverride",
            name="description",
            field=models.TextField(blank=True, max_length=2000, verbose_name="Descripción (EN)"),
        ),
        migrations.AlterField(
            model_name="seooverride",
            name="og_description",
            field=models.TextField(blank=True, max_length=2000, verbose_name="Descripción Open Graph (EN)"),
        ),
        migrations.AlterField(
            model_name="seooverride",
            name="og_title",
            field=models.CharField(blank=True, max_length=512, verbose_name="Título Open Graph (EN)"),
        ),
        migrations.AlterField(
            model_name="seooverride",
            name="page_key",
            field=models.CharField(
                blank=True,
                choices=[
                    ("home", "Inicio"),
                    ("popular", "Videos populares"),
                    ("latest", "Videos recientes"),
                    ("categories", "Categorías"),
                    ("actors", "Actores"),
                    ("studios", "Estudios"),
                    ("positions", "Posiciones"),
                    ("privacy", "Privacidad y cookies"),
                ],
                max_length=40,
                verbose_name="Página",
            ),
        ),
        migrations.AlterField(
            model_name="seooverride",
            name="title",
            field=models.CharField(blank=True, max_length=512, verbose_name="Título (EN)"),
        ),
        migrations.AlterField(
            model_name="seooverride",
            name="twitter_description",
            field=models.TextField(blank=True, max_length=2000, verbose_name="Descripción Twitter Card (EN)"),
        ),
        migrations.AlterField(
            model_name="seooverride",
            name="twitter_title",
            field=models.CharField(blank=True, max_length=512, verbose_name="Título Twitter Card (EN)"),
        ),
        migrations.AlterField(
            model_name="seosettings",
            name="description",
            field=models.TextField(blank=True, max_length=2000, verbose_name="Descripción (EN)"),
        ),
        migrations.AlterField(
            model_name="seosettings",
            name="description_template",
            field=models.TextField(blank=True, default="{{descripcion}}", max_length=2000, verbose_name="Plantilla global de descripción (EN)"),
        ),
        migrations.AlterField(
            model_name="seosettings",
            name="language_code",
            field=models.CharField(blank=True, default="en", max_length=20, verbose_name="Idioma principal (vacío: configuración de Django)"),
        ),
        migrations.AlterField(
            model_name="seosettings",
            name="og_description",
            field=models.TextField(blank=True, max_length=2000, verbose_name="Descripción Open Graph (EN)"),
        ),
        migrations.AlterField(
            model_name="seosettings",
            name="og_title",
            field=models.CharField(blank=True, max_length=512, verbose_name="Título Open Graph (EN)"),
        ),
        migrations.AlterField(
            model_name="seosettings",
            name="title",
            field=models.CharField(blank=True, max_length=512, verbose_name="Título (EN)"),
        ),
        migrations.AlterField(
            model_name="seosettings",
            name="title_template",
            field=models.CharField(blank=True, default="{{titulo}} {{separador}} {{marca}}", max_length=512, verbose_name="Plantilla global de título (EN)"),
        ),
        migrations.AlterField(
            model_name="seosettings",
            name="twitter_description",
            field=models.TextField(blank=True, max_length=2000, verbose_name="Descripción Twitter Card (EN)"),
        ),
        migrations.AlterField(
            model_name="seosettings",
            name="twitter_title",
            field=models.CharField(blank=True, max_length=512, verbose_name="Título Twitter Card (EN)"),
        ),
        migrations.AlterField(
            model_name="seotemplate",
            name="description",
            field=models.TextField(blank=True, max_length=2000, verbose_name="Descripción (EN)"),
        ),
        migrations.AlterField(
            model_name="seotemplate",
            name="og_description",
            field=models.TextField(blank=True, max_length=2000, verbose_name="Descripción Open Graph (EN)"),
        ),
        migrations.AlterField(
            model_name="seotemplate",
            name="og_title",
            field=models.CharField(blank=True, max_length=512, verbose_name="Título Open Graph (EN)"),
        ),
        migrations.AlterField(
            model_name="seotemplate",
            name="page_type",
            field=models.CharField(
                choices=[
                    ("home", "Página principal"),
                    ("video", "Video individual"),
                    ("category", "Categoría"),
                    ("actor", "Perfil de actor"),
                    ("studio", "Estudio"),
                    ("position", "Posición"),
                    ("catalog", "Catálogo y búsquedas"),
                    ("paginated", "Página paginada"),
                    ("institutional", "Página institucional"),
                    ("public", "Otra página pública"),
                ],
                max_length=24,
                verbose_name="Tipo de página",
            ),
        ),
        migrations.AlterField(
            model_name="seotemplate",
            name="title",
            field=models.CharField(blank=True, max_length=512, verbose_name="Título (EN)"),
        ),
        migrations.AlterField(
            model_name="seotemplate",
            name="twitter_description",
            field=models.TextField(blank=True, max_length=2000, verbose_name="Descripción Twitter Card (EN)"),
        ),
        migrations.AlterField(
            model_name="seotemplate",
            name="twitter_title",
            field=models.CharField(blank=True, max_length=512, verbose_name="Título Twitter Card (EN)"),
        ),
    ]
