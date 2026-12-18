from types import SimpleNamespace
from unittest.mock import patch
from xml.etree.ElementTree import fromstring

from django.core.cache import cache
from django_redis.serializers.json import JSONSerializer
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.translation import override

from ..models import Actor, Categoria, EstadoRevision, Estudio, Postura, Videos


NAMESPACE = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
XHTML = "{http://www.w3.org/1999/xhtml}"
VIDEO_NS = "{http://www.google.com/schemas/sitemap-video/1.1}"
PUBLIC_ORIGIN = "https://soplax.example"
EN_STATIC_PATHS = (
    "/en/",
    "/en/popular/",
    "/en/latest/",
    "/en/categories/",
    "/en/actors/",
    "/en/studios/",
    "/en/privacy/",
)
ES_STATIC_PATHS = (
    "/es/",
    "/es/populares/",
    "/es/recientes/",
    "/es/categorias/",
    "/es/actores/",
    "/es/estudios/",
    "/es/privacidad/",
)


@override_settings(
    PUBLIC_BASE_URL=PUBLIC_ORIGIN, ALLOWED_HOSTS=["preview.example", "soplax.example"],
    SEO_HUB_MIN_INDEXABLE_VIDEOS=1, SEO_HUB_MIN_VIDEOS_CON_TEXTO=1,
)
class VideoSitemapTests(TestCase):
    def setUp(self):
        cache.clear()
    def _get(self, path):
        return self.client.get(path, HTTP_HOST="preview.example")

    def _locations(self, response, root_tag, entry_tag):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"].split(";", 1)[0], "application/xml")
        root = fromstring(response.content)
        self.assertEqual(root.tag, f"{NAMESPACE}{root_tag}")
        return [node.text for node in root.findall(f"{NAMESPACE}{entry_tag}/{NAMESPACE}loc")]

    def test_paginated_sitemaps_use_public_origin_hreflang_and_playable_video_order(self):
        first = Videos.objects.create(nombre="Primer video", video="first.mp4", visitas=0)
        Videos.objects.create(nombre="Sin archivo", video="", visitas=0)
        second = Videos.objects.create(nombre="Segundo video", video="second.mp4", visitas=0, es_premium=False)
        third = Videos.objects.create(nombre="Tercer video", video="third.mp4", visitas=0)
        first_page = reverse("sitemap_videos", kwargs={"page": 1})
        second_page = reverse("sitemap_videos", kwargs={"page": 2})
        with override("es"):
            spanish_paths = [video.get_absolute_url() for video in (first, second, third)]

        with patch("app.video_sitemaps.VIDEOS_PER_SITEMAP", 2):
            with self.assertNumQueries(4):
                index = self._get(reverse("sitemap_index"))
            with self.assertNumQueries(2):
                first_response = self._get(first_page)
            self.assertEqual(
                self._locations(index, "sitemapindex", "sitemap"),
                [f"{PUBLIC_ORIGIN}{first_page}", f"{PUBLIC_ORIGIN}{second_page}"],
            )
            self.assertEqual(
                self._locations(first_response, "urlset", "url"),
                [f"{PUBLIC_ORIGIN}{path}" for path in (
                    *EN_STATIC_PATHS, first.get_absolute_url(), second.get_absolute_url(),
                    *ES_STATIC_PATHS, *spanish_paths[:2],
                )],
            )
            root = fromstring(first_response.content)
            first_url = root.find(f"{NAMESPACE}url")
            alternates = {link.attrib["hreflang"]: link.attrib["href"] for link in first_url.findall(f"{XHTML}link")}
            self.assertEqual(alternates, {
                "en": f"{PUBLIC_ORIGIN}/en/",
                "es": f"{PUBLIC_ORIGIN}/es/",
                "x-default": f"{PUBLIC_ORIGIN}/en/",
            })
            self.assertEqual(
                self._locations(self._get(second_page), "urlset", "url"),
                [f"{PUBLIC_ORIGIN}{third.get_absolute_url()}", f"{PUBLIC_ORIGIN}{spanish_paths[2]}"],
            )
            self.assertEqual(self._get(reverse("sitemap_videos", kwargs={"page": 3})).status_code, 404)

    @override_settings(SEO_HUB_MIN_INDEXABLE_VIDEOS=2, SEO_HUB_MIN_VIDEOS_CON_TEXTO=2)
    def test_approved_actors_and_indexable_taxonomies_are_published_in_sitemaps(self):
        approved = Actor.objects.create(nombre="Clara Vance", estado=EstadoRevision.APROBADO)
        Actor.objects.create(nombre="Pending Performer", estado=EstadoRevision.PENDIENTE)
        studio = Estudio.objects.create(nombre="Velvet Films", estado=EstadoRevision.APROBADO)
        Estudio.objects.create(nombre="Draft Studio", estado=EstadoRevision.PENDIENTE)
        category = Categoria.objects.create(nombre="POV")
        cat_thin = Categoria.objects.create(nombre="Thin Category")
        Categoria.objects.create(nombre="Empty Category")
        pos_rich = Postura.objects.create(nombre="Doggy Style")

        v1 = Videos.objects.create(nombre="Scene One", video="one.mp4", visitas=0, estudio=studio)
        v2 = Videos.objects.create(nombre="Scene Two", video="two.mp4", visitas=0, estudio=studio)
        v1.categorias.add(category, cat_thin)
        v2.categorias.add(category)
        v1.actores.add(approved)
        v2.actores.add(approved)
        v1.posturas.add(pos_rich)
        v2.posturas.add(pos_rich)

        index_locs = self._locations(self._get(reverse("sitemap_index")), "sitemapindex", "sitemap")
        for route in ("sitemap_actors", "sitemap_categories", "sitemap_studios"):
            self.assertIn(f"{PUBLIC_ORIGIN}{reverse(route, kwargs={'page': 1})}", index_locs)
        self.assertNotIn(f"{PUBLIC_ORIGIN}{reverse('sitemap_positions', kwargs={'page': 1})}", index_locs)

        with override("es"):
            es_actor = approved.get_absolute_url()
            es_cat = category.get_absolute_url()
            es_studio = studio.get_absolute_url()

        self.assertEqual(
            self._locations(self._get(reverse("sitemap_actors", kwargs={"page": 1})), "urlset", "url"),
            [f"{PUBLIC_ORIGIN}{approved.get_absolute_url()}", f"{PUBLIC_ORIGIN}{es_actor}"],
        )
        # Category with only 1 video stays out of sitemap until >= 2 public videos.
        self.assertEqual(
            self._locations(self._get(reverse("sitemap_categories", kwargs={"page": 1})), "urlset", "url"),
            [f"{PUBLIC_ORIGIN}{category.get_absolute_url()}", f"{PUBLIC_ORIGIN}{es_cat}"],
        )
        self.assertEqual(
            self._locations(self._get(reverse("sitemap_studios", kwargs={"page": 1})), "urlset", "url"),
            [f"{PUBLIC_ORIGIN}{studio.get_absolute_url()}", f"{PUBLIC_ORIGIN}{es_studio}"],
        )
        # Retired positions sitemap responds 410 Gone.
        gone = self._get(reverse("sitemap_positions", kwargs={"page": 1}))
        self.assertEqual(gone.status_code, 410)
        self.assertEqual(gone["X-Robots-Tag"], "noindex, nofollow")

    def test_sitemap_responses_are_cached_outside_transactions(self):
        category = Categoria.objects.create(nombre="Anal")
        v1 = Videos.objects.create(nombre="Clip A", video="a.mp4", visitas=0)
        v2 = Videos.objects.create(nombre="Clip B", video="b.mp4", visitas=0)
        v1.categorias.add(category)
        v2.categorias.add(category)
        url = reverse("sitemap_categories", kwargs={"page": 1})
        with patch("app.video_sitemaps.connection", SimpleNamespace(in_atomic_block=False)):
            first = self._get(url)
            self.assertEqual(first.status_code, 200)
            with self.assertNumQueries(0):
                second = self._get(url)
            self.assertEqual(second.content, first.content)

    def test_sitemap_cache_round_trips_through_the_production_json_serializer(self):
        serializer = JSONSerializer({})
        store = {}
        json_cache = SimpleNamespace(
            get=lambda key: serializer.loads(store[key]) if key in store else None,
            set=lambda key, value, timeout: store.__setitem__(key, serializer.dumps(value)),
        )
        Videos.objects.create(nombre="Clip A", video="a.mp4", visitas=0)
        url = reverse("sitemap_index")
        with patch("app.video_sitemaps.connection", SimpleNamespace(in_atomic_block=False)), patch(
            "app.video_sitemaps.cache", json_cache
        ):
            first = self._get(url)
            self.assertEqual(first.status_code, 200)
            self.assertTrue(store)
            with self.assertNumQueries(0):
                second = self._get(url)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.content, first.content)

    @override_settings(PUBLIC_THUMBNAIL_BASE_URL="https://thumbs.soplax.example")
    def test_video_sitemap_metadata_activates_only_with_stable_thumbnail_and_preview(self):
        Videos.objects.create(
            nombre="HD Scene",
            descripcion="High definition stream. Estudio: Test Studio | Intérpretes: Jane Doe | Estreno: 2025-01-01 | Etiquetas: POV",
            video="scene.mp4",
            miniatura="upload/Miniaturas/Premium/hd-scene.webp",
            preview="upload/previews/hd-scene.mp4",
            duracion_segundos=610,
            visitas=0,
        )
        Videos.objects.create(
            nombre="No Preview Yet",
            descripcion="Waiting on preview worker.",
            video="scene2.mp4",
            miniatura="upload/Miniaturas/Premium/no-preview.webp",
            preview="",
            duracion_segundos=300,
            visitas=0,
        )
        response = self._get(reverse("sitemap_videos", kwargs={"page": 1}))
        self.assertEqual(response["Cache-Control"], "public, max-age=300, stale-while-revalidate=600")
        root = fromstring(response.content)
        video_tags = root.findall(f".//{VIDEO_NS}video")
        # Only the video with BOTH thumbnail and preview emits <video:video> (2 entries: en + es).
        self.assertEqual(len(video_tags), 2)
        self.assertEqual(
            video_tags[0].find(f"{VIDEO_NS}thumbnail_loc").text,
            "https://thumbs.soplax.example/upload/Miniaturas/Premium/hd-scene.webp",
        )
        self.assertEqual(
            video_tags[0].find(f"{VIDEO_NS}content_loc").text,
            "https://thumbs.soplax.example/upload/previews/hd-scene.mp4",
        )
        self.assertEqual(video_tags[0].find(f"{VIDEO_NS}family_friendly").text, "no")
        self.assertEqual(video_tags[0].find(f"{VIDEO_NS}duration").text, "610")
        self.assertEqual(video_tags[0].find(f"{VIDEO_NS}description").text, "High definition stream.")

    @override_settings(PUBLIC_THUMBNAIL_BASE_URL="https://thumbs.soplax.example")
    def test_video_sitemap_uses_the_spanish_texts_for_the_es_entry(self):
        Videos.objects.create(
            nombre="Night Nurse", descripcion="English text.", nombre_es="Enfermera de noche", descripcion_es="Texto en español.",
            video="scene.mp4", miniatura="upload/Miniaturas/Premium/n.webp", preview="upload/previews/n.mp4", visitas=0,
        )
        root = fromstring(self._get(reverse("sitemap_videos", kwargs={"page": 1})).content)
        texts = {
            entry.find(f"{NAMESPACE}loc").text.split("/")[3]: (
                entry.find(f".//{VIDEO_NS}title").text, entry.find(f".//{VIDEO_NS}description").text,
            )
            for entry in root.findall(f"{NAMESPACE}url") if entry.find(f".//{VIDEO_NS}video") is not None
        }
        self.assertEqual(texts, {"en": ("Night Nurse", "English text."), "es": ("Enfermera de noche", "Texto en español.")})

    def test_empty_catalog_still_lists_directory_routes(self):
        first_page = reverse("sitemap_videos", kwargs={"page": 1})
        self.assertEqual(
            self._locations(self._get(reverse("sitemap_index")), "sitemapindex", "sitemap"),
            [f"{PUBLIC_ORIGIN}{first_page}"],
        )
        self.assertEqual(
            self._locations(self._get(first_page), "urlset", "url"),
            [f"{PUBLIC_ORIGIN}{path}" for path in (*EN_STATIC_PATHS, *ES_STATIC_PATHS)],
        )
        self.assertEqual(self._get(reverse("sitemap_videos", kwargs={"page": 0})).status_code, 404)
        for route in ("sitemap_actors", "sitemap_categories", "sitemap_studios"):
            self.assertEqual(self._get(reverse(route, kwargs={"page": 1})).status_code, 404)
        self.assertEqual(self._get(reverse("sitemap_positions", kwargs={"page": 1})).status_code, 410)

    def test_robots_advertises_sitemap_disallows_internal_routes_and_allows_old_paths(self):
        response = self._get(reverse("robots_txt"))
        body = response.content.decode()
        self.assertIn("User-agent: *\nAllow: /\n", body)
        for rule in ("Disallow: /admin/", "Disallow: /api/", "Disallow: /en/accounts/", "Disallow: /*?search=", "Sitemap: https://soplax.example/sitemap.xml"):
            self.assertIn(rule, body)
        for old_path in ("/play/", "/videos/", "/watch/"):
            self.assertNotIn(f"Disallow: {old_path}", body)
        self.assertEqual(response["Content-Type"].split(";", 1)[0], "text/plain")
        self.assertEqual(response["Cache-Control"], "public, max-age=300, stale-while-revalidate=600")
