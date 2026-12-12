from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('app', '0024_clics_diarios'),
    ]

    operations = [
        migrations.AddField(
            model_name='videos',
            name='saltos',
            field=models.JSONField(blank=True, default=list, editable=False),
        ),
    ]
