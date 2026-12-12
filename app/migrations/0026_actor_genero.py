from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('app', '0025_videos_saltos'),
    ]

    operations = [
        migrations.AddField(
            model_name='actor',
            name='genero',
            field=models.CharField(blank=True, choices=[('mujer', 'Mujer'), ('hombre', 'Hombre'), ('trans', 'Trans')], db_index=True, default='', help_text='Define la pestaña del directorio de actores. Sin dato, el perfil solo aparece en «Todos».', max_length=8, verbose_name='género'),
        ),
    ]
