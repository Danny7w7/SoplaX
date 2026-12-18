import json
import tempfile
from io import StringIO
from pathlib import Path

from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.translation import override

from ..models import Actor, Categoria, EstadoRevision, Estudio, Videos
from ..seo.indexacion import es_indexable
from ..seo.indexnow import collect_public_urls
from .test_seo import HeadParser

NOINDEX = [{"name": "robots", "content": "noindex, follow"}]
TEXTO_LARGO = "Own biography text. " * 20  # 400 caracteres


@override_settings(
    PUBLIC_BASE_URL="https://soplax.example",
    SFW_ENABLED=False,
    ADS_ENABLED=False,
    ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False,
    GOOGLE_TAG_MANAGER_ENABLED=False,
    HOME_ADS={},
    PLAY_ADS={},
    PREROLL_VAST_URL="",
    PAUSE_AD_VAST_URL="",
    POPUNDER_ENABLED=False,
    SEO_HUB_MIN_INDEXABLE_VIDEOS=3,
    SEO_HUB_MIN_VIDEOS_CON_TEXTO=2,
    SEO_HUB_TEXTO_PROPIO_MIN=300,
    SEO_CATEGORIAS_NO_INDEXABLES=("schoolgirl",),
)
class IndexacionHubsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.studio = Estudio.objects.create(nombre="Velvet Films", estado=EstadoRevision.APROBADO)
        cls.thin_studio = Estudio.objects.create(nombre="Tiny Films", estado=EstadoRevision.APROBADO)
        cls.rich = Actor.objects.create(nombre="Rich Performer", estado=EstadoRevision.APROBADO)
        cls.thin = Actor.objects.create(nombre="Thin Performer", estado=EstadoRevision.APROBADO)
        cls.thin_with_bio = Actor.objects.create(
            nombre="Bio Performer", biografia=TEXTO_LARGO, estado=EstadoRevision.APROBADO,
        )
        cls.empty = Actor.objects.create(nombre="Empty Performer", estado=EstadoRevision.APROBADO)
        cls.threesome = Categoria.objects.create(nombre="Threesome", nombre_es="Trío", descripcion_es="Escenas de tríos.")
        cls.blocked = Categoria.objects.create(nombre="Schoolgirl")
        videos = [
            Videos.objects.create(nombre=f"Scene {n}", video=f"qa/{n}.mp4", visitas=n, estudio=cls.studio)
            for n in range(1, 4)
        ]
        for video in videos:
            video.actores.add(cls.rich)
            video.categorias.add(cls.threesome, cls.blocked)
        for video in videos[:2]:
            video.actores.add(cls.thin, cls.thin_with_bio)
        Videos.objects.create(nombre="Lonely", video="qa/4.mp4", visitas=0, estudio=cls.thin_studio)

    def setUp(self):
        cache.clear()

    def _robots(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return HeadParser(response.content.decode()).matching("meta", "name", "robots")

    def test_threshold_rule(self):
        self.assertTrue(es_indexable(3))
        self.assertFalse(es_indexable(2))
        self.assertTrue(es_indexable(2, TEXTO_LARGO))
        self.assertFalse(es_indexable(1, TEXTO_LARGO))
        self.assertFalse(es_indexable(10, slug_categoria="schoolgirl"))

    def test_actor_and_studio_pages_follow_threshold(self):
        self.assertEqual(self._robots(self.rich.get_absolute_url()), [])
        self.assertEqual(self._robots(self.thin.get_absolute_url()), NOINDEX)
        self.assertEqual(self._robots(self.thin_with_bio.get_absolute_url()), [])
        self.assertEqual(self._robots(self.empty.get_absolute_url()), NOINDEX)
        self.assertEqual(self._robots(self.studio.get_absolute_url()), [])
        self.assertEqual(self._robots(self.thin_studio.get_absolute_url()), NOINDEX)

    def test_blocked_category_is_noindex_and_hidden(self):
        self.assertEqual(self._robots(self.blocked.get_absolute_url()), NOINDEX)
        self.assertEqual(self._robots(self.threesome.get_absolute_url()), [])
        directory = self.client.get(reverse("categories_index"))
        self.assertContains(directory, "Threesome")
        self.assertNotContains(directory, "Schoolgirl")

    def test_sitemaps_and_indexnow_list_only_indexable_hubs(self):
        def sitemap(route):
            return self.client.get(reverse(route, kwargs={"page": 1})).content.decode()

        actors = sitemap("sitemap_actors")
        self.assertIn(self.rich.get_absolute_url(), actors)
        self.assertIn(self.thin_with_bio.get_absolute_url(), actors)
        self.assertNotIn(self.thin.get_absolute_url(), actors)
        self.assertNotIn(self.empty.get_absolute_url(), actors)
        categories = sitemap("sitemap_categories")
        self.assertIn(self.threesome.get_absolute_url(), categories)
        self.assertNotIn(self.blocked.get_absolute_url(), categories)
        studios = sitemap("sitemap_studios")
        self.assertIn(self.studio.get_absolute_url(), studios)
        self.assertNotIn(self.thin_studio.get_absolute_url(), studios)

        urls = collect_public_urls(languages=["en"])
        with override("en"):
            self.assertIn(f"https://soplax.example{self.rich.get_absolute_url()}", urls)
            self.assertNotIn(f"https://soplax.example{self.thin.get_absolute_url()}", urls)
            self.assertNotIn(f"https://soplax.example{self.blocked.get_absolute_url()}", urls)
            self.assertNotIn(f"https://soplax.example{self.thin_studio.get_absolute_url()}", urls)

    def test_spanish_name_description_and_biography(self):
        Actor.objects.filter(pk=self.rich.pk).update(biografia="English bio.", biografia_es="Biografía en español.")
        with override("es"):
            category_path = self.threesome.get_absolute_url()
            actor_path = self.rich.get_absolute_url()
        es_category = self.client.get(category_path).content.decode()
        self.assertIn("<title>Trío", es_category)
        self.assertIn("Escenas de tríos.", es_category)
        en_category = self.client.get(self.threesome.get_absolute_url()).content.decode()
        self.assertIn("<title>Threesome", en_category)
        self.assertNotIn("Trío", en_category)
        self.assertContains(self.client.get(actor_path), "Biografía en español.")
        en_actor = self.client.get(self.rich.get_absolute_url())
        self.assertContains(en_actor, "English bio.")
        self.assertNotContains(en_actor, "Biografía en español.")


class CargarTextosHubsTests(TestCase):
    def setUp(self):
        self.category = Categoria.objects.create(nombre="Couple")
        self.actor = Actor.objects.create(nombre="Some Performer", biografia="Old bio.")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _run(self, data, *flags):
        path = Path(self.tmp.name) / "textos.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        out = StringIO()
        call_command("cargar_textos_hubs", str(path), *flags, stdout=out)
        return out.getvalue()

    def test_dry_run_by_default_then_apply(self):
        data = {
            "categorias": [{"slug": "couple", "nombre_es": "Pareja"}],
            "actores": [{"id": self.actor.pk, "biografia": "New bio.", "biografia_es": "Nueva biografía."}],
        }
        output = self._run(data)
        self.assertIn("Simulación: 2 registros y 3 campos", output)
        self.category.refresh_from_db()
        self.assertEqual(self.category.nombre_es, "")
        self.assertIn("Guardados 2 registros", self._run(data, "--aplicar"))
        self.category.refresh_from_db()
        self.actor.refresh_from_db()
        self.assertEqual(self.category.nombre_es, "Pareja")
        self.assertEqual((self.actor.biografia, self.actor.biografia_es), ("New bio.", "Nueva biografía."))
        self.assertIn("Simulación: 0 registros", self._run(data))

    def test_any_error_aborts_the_whole_file(self):
        data = {
            "categorias": [{"slug": "couple", "nombre_es": "Pareja"}, {"slug": "missing", "nombre_es": "X"}],
            "actores": [{"id": self.actor.pk, "nombre": "Renamed"}],
        }
        with self.assertRaisesMessage(CommandError, "no se aplicó nada"):
            self._run(data, "--aplicar")
        self.category.refresh_from_db()
        self.assertEqual(self.category.nombre_es, "")
