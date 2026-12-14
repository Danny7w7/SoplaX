import re
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from ..models import Categoria, Videos
from ..video_durations import VideoDurationError, VideoProbe


def video(nombre, **fields):
    return Videos.objects.create(
        nombre=nombre, video=f"upload/videos/{nombre}.mp4",
        miniatura=f"upload/Miniaturas/Premium/{nombre}.webp", visitas=0, **fields,
    )


class FeaturedSkipsVerticalTests(TestCase):
    def test_featured_poster_skips_vertical_videos_but_the_grid_keeps_them(self):
        horizontal = video("horizontal")
        vertical = video("vertical-clip")
        vertical.categorias.add(Categoria.objects.create(nombre="Vertical"))

        response = self.client.get(reverse("home"))

        self.assertEqual(response.context["videos"][0], vertical)
        self.assertEqual(response.context["featured"], horizontal)
        self.assertContains(response, f'id="featured-video-duration-{horizontal.pk}"', count=0)
        self.assertContains(response, f'<h2 class="hero__title" id="hero-title">{horizontal.nombre}</h2>', html=True)
        self.assertContains(response, vertical.get_absolute_url())

    def test_each_card_keeps_its_own_thumbnail_when_the_featured_video_is_not_first(self):
        horizontal = video("horizontal")
        vertical = video("vertical-clip")
        vertical.categorias.add(Categoria.objects.create(nombre="Vertical"))

        html = self.client.get(reverse("home")).content.decode()

        def card_thumbnail(item):
            card = re.search(
                rf'<a class="video-card__link" href="{re.escape(item.get_absolute_url())}".*?'
                r'class="video-card__thumb".*?src="([^"]*)"', html, re.S,
            )
            return card.group(1)

        self.assertIn("vertical-clip.webp", card_thumbnail(vertical))
        self.assertIn("horizontal.webp", card_thumbnail(horizontal))

    def test_home_without_horizontal_videos_shows_no_featured_poster(self):
        video("solo-vertical").categorias.add(Categoria.objects.create(nombre="Vertical"))

        response = self.client.get(reverse("home"))

        self.assertIsNone(response.context["featured"])
        self.assertNotContains(response, 'class="hero"')
        self.assertNotContains(response, 'rel="preload" as="image"')


@patch("app.management.commands.marcar_videos_verticales.read_stored_video_probe")
class MarcarVideosVerticalesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.horizontal = video("horizontal")
        cls.vertical = video("vertical-clip")
        cls.unreadable = video("roto")

    def run_command(self, *args):
        out, err = StringIO(), StringIO()
        call_command("marcar_videos_verticales", *args, stdout=out, stderr=err)
        return out.getvalue(), err.getvalue()

    def probe(self, _storage, key):
        if "roto" in key:
            raise VideoDurationError("No se pudo leer el archivo MP4.")
        return VideoProbe(60, "vertical" in key)

    def test_dry_run_lists_vertical_videos_without_writing(self, probe):
        probe.side_effect = self.probe

        out, err = self.run_command()

        self.assertIn(f"Video {self.vertical.pk}: vertical", out)
        self.assertIn("Simulación: 1 videos verticales de 3 revisados. Errores de lectura: 1.", out)
        self.assertIn(f"Video {self.unreadable.pk}: No se pudo leer", err)
        self.assertFalse(Categoria.objects.exists())

    def test_apply_tags_vertical_videos_once_and_skips_them_next_time(self, probe):
        probe.side_effect = self.probe

        out, _ = self.run_command("--aplicar")

        self.assertIn("Aplicado: 1 videos verticales", out)
        self.assertEqual(list(self.vertical.categorias.values_list("slug", flat=True)), ["vertical"])
        self.assertFalse(self.horizontal.categorias.exists())

        probe.reset_mock()
        self.run_command("--aplicar", "--video", str(self.vertical.pk))
        probe.assert_not_called()
        self.assertEqual(Categoria.objects.count(), 1)

    def test_reuses_an_existing_vertical_category(self, probe):
        probe.side_effect = self.probe
        existing = Categoria.objects.create(nombre="Vertical", slug="videos-verticales")

        self.run_command("--aplicar", "--video", str(self.vertical.pk))

        self.assertEqual(list(self.vertical.categorias.all()), [existing])
        self.assertEqual(probe.call_count, 1)
