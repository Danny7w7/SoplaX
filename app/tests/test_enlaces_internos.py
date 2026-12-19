from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.translation import override

from ..models import Actor, Categoria, EstadoRevision, Estudio, Videos
from .test_seo import HeadParser


def title_of(response):
    html = response.content.decode()
    return html.split("<title>", 1)[1].split("</title>", 1)[0]


@override_settings(
    PUBLIC_BASE_URL="https://soplax.example", SFW_ENABLED=False, ADS_ENABLED=False, ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False, GOOGLE_TAG_MANAGER_ENABLED=False, HOME_ADS={}, PLAY_ADS={},
    PREROLL_VAST_URL="", PAUSE_AD_VAST_URL="", POPUNDER_ENABLED=False,
    SEO_HUB_MIN_INDEXABLE_VIDEOS=3, SEO_HUB_MIN_VIDEOS_CON_TEXTO=2, SEO_CATEGORIAS_NO_INDEXABLES=("schoolgirl",),
)
class EnlacesInternosTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.studio = Estudio.objects.create(nombre="Jules Jordan", estado=EstadoRevision.APROBADO)
        cls.jules = Actor.objects.create(nombre="Jules Jordan", estado=EstadoRevision.APROBADO)
        cls.star = Actor.objects.create(nombre="Elena Cross", estado=EstadoRevision.APROBADO)
        cls.partner = Actor.objects.create(nombre="Max Stone", estado=EstadoRevision.APROBADO)
        cls.blowjob = Categoria.objects.create(nombre="Blowjob", nombre_es="Mamada")
        cls.anal = Categoria.objects.create(nombre="Anal")
        cls.thin = Categoria.objects.create(nombre="Rare Tag")
        cls.blocked = Categoria.objects.create(nombre="Schoolgirl")
        cls.videos = [
            Videos.objects.create(nombre=f"Scene {n}", video=f"qa/{n}.mp4", visitas=n, estudio=cls.studio) for n in range(1, 4)
        ]
        for video in cls.videos:
            video.actores.add(cls.star, cls.partner)
            video.categorias.add(cls.blowjob, cls.anal, cls.blocked)
        cls.videos[0].categorias.add(cls.thin)

    def setUp(self):
        cache.clear()

    def test_actor_title_counts_scenes_in_both_languages(self):
        self.assertEqual(title_of(self.client.get(self.star.get_absolute_url())), "Elena Cross Porn Videos – 3 Free HD Scenes · SoplaX")
        with override("es"):
            path = self.star.get_absolute_url()
        self.assertEqual(title_of(self.client.get(path)), "Videos porno de Elena Cross – 3 escenas HD gratis · SoplaX")

    def test_actor_links_to_co_stars_and_top_categories(self):
        html = self.client.get(self.star.get_absolute_url()).content.decode()
        self.assertIn('id="actor-co-stars"', html)
        self.assertIn(f'href="{self.partner.get_absolute_url()}"', html)
        self.assertIn(f'href="{self.blowjob.get_absolute_url()}"', html)
        self.assertNotIn(self.blocked.get_absolute_url(), html)

    def test_studio_title_is_disambiguated_from_actor_with_same_name(self):
        self.assertEqual(
            title_of(self.client.get(self.studio.get_absolute_url())), "Jules Jordan Studio Free HD Porn Videos · SoplaX",
        )

    def test_watch_page_links_only_main_categories(self):
        video = self.videos[0]
        html = self.client.get(video.get_absolute_url()).content.decode()
        tags = html.split('id="video-categories"', 1)[1].split("</ul>", 1)[0]
        self.assertIn(f'href="{self.blowjob.get_absolute_url()}"', tags)
        self.assertIn(f'href="{self.anal.get_absolute_url()}"', tags)
        self.assertNotIn(self.thin.get_absolute_url(), tags)
        self.assertNotIn(self.blocked.get_absolute_url(), tags)
        self.assertIn("Rare Tag", tags)
        self.assertLess(tags.index("Anal"), tags.index("Rare Tag"))

    def test_home_has_visible_h1_and_hub_links(self):
        html = self.client.get(reverse("home")).content.decode()
        self.assertIn('<h1 class="home-intro__title"', html)
        self.assertNotIn('<h1 class="visually-hidden"', html)
        self.assertIn('id="home-top-categories"', html)
        self.assertIn(f'href="{self.blowjob.get_absolute_url()}"', html)
        self.assertIn('id="home-top-performers"', html)
        self.assertIn(f'href="{self.star.get_absolute_url()}"', html)
        self.assertNotIn(f'href="{self.blocked.get_absolute_url()}"', html.split('id="home-top-categories"', 1)[1])
        with override("es"):
            es_html = self.client.get(reverse("home")).content.decode()
        self.assertIn("Categorías principales", es_html)
        self.assertIn(">Mamada<", es_html)
