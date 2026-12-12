from django.test import TestCase, override_settings
from django.urls import reverse

from ..models import Categoria, Videos
from ..reproducciones import FEATURED_NEW_SLOTS, con_reproducciones, ordenar_catalogo_inicio


@override_settings(DISPLAY_VIEWS_BOOST_ENABLED=False)
class HomeTrendingBadgeTests(TestCase):
    def setUp(self):
        # The oldest video is by far the most viewed; the rest are new and unseen.
        self.popular = Videos.objects.create(
            nombre="Clásico", video="upload/videos/example.mp4", visitas=5000,
        )
        Videos.objects.bulk_create([
            Videos(nombre=f"Nuevo {number}", video="upload/videos/example.mp4", visitas=0)
            for number in range(12)
        ])

    def test_only_videos_brought_up_by_popularity_are_flagged(self):
        videos = list(ordenar_catalogo_inicio(con_reproducciones(Videos.objects.publicos())))
        flagged = [video.pk for video in videos if video.popular_pick]
        self.assertEqual(flagged, [self.popular.pk])
        self.assertGreaterEqual(videos.index(self.popular), FEATURED_NEW_SLOTS)
        self.assertLess(videos.index(self.popular), len(videos) - 1)

    def test_home_shows_the_badge_but_search_does_not(self):
        home = self.client.get(reverse("home")).content.decode()
        self.assertEqual(home.count('class="video-badge"'), 1)
        self.assertIn(f'aria-describedby="card-video-trending-{self.popular.pk}"', home)
        self.assertIn("Trending", home)

        results = self.client.get(reverse("home"), {"search": "Clásico"}).content.decode()
        self.assertNotIn('class="video-badge"', results)


@override_settings(DISPLAY_VIEWS_BOOST_ENABLED=False, SFW_ENABLED=False, ACCESS_GATE_ENABLED=False)
class CategoryTrendingMixTests(TestCase):
    def setUp(self):
        self.category = Categoria.objects.create(nombre="POV")
        self.popular = Videos.objects.create(
            nombre="Clásico POV", video="upload/videos/example.mp4", visitas=5000,
        )
        self.popular.categorias.add(self.category)
        for number in range(12):
            video = Videos.objects.create(nombre=f"Nuevo POV {number}", video="upload/videos/example.mp4", visitas=0)
            video.categorias.add(self.category)
        # A hugely viewed video outside the category must not take part in its mix.
        Videos.objects.create(nombre="Otra", video="upload/videos/example.mp4", visitas=90000)

    def test_category_mixes_its_popular_video_among_the_newest(self):
        response = self.client.get(self.category.get_absolute_url())
        videos = list(response.context["videos"])
        self.assertEqual(len(videos), 13)
        self.assertEqual([video.pk for video in videos if video.popular_pick], [self.popular.pk])
        position = videos.index(self.popular)
        self.assertGreaterEqual(position, FEATURED_NEW_SLOTS)
        self.assertLess(position, len(videos) - 1)
        self.assertIn(f'aria-describedby="card-video-trending-{self.popular.pk}"', response.content.decode())
