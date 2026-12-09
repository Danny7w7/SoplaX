from unittest.mock import patch
from xml.etree.ElementTree import fromstring

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.translation import override

from ..models import Actor, EstadoRevision, Videos


NAMESPACE = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
XHTML = "{http://www.w3.org/1999/xhtml}"
VIDEO_NS = "{http://www.google.com/schemas/sitemap-video/1.1}"
PUBLIC_ORIGIN = "https://soplax.example"


@override_settings(PUBLIC_BASE_URL=PUBLIC_ORIGIN, ALLOWED_HOSTS=["preview.example", "soplax.example"])
class VideoSitemapTests(TestCase):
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
            with self.assertNumQueries(2):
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
                    "/en/", "/en/privacy/", first.get_absolute_url(), second.get_absolute_url(),
                    "/es/", "/es/privacidad/", *spanish_paths[:2],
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

    def test_approved_actors_are_published_in_actor_sitemap(self):
        approved = Actor.objects.create(nombre="Clara Vance", estado=EstadoRevision.APROBADO)
        Actor.objects.create(nombre="Pending Performer", estado=EstadoRevision.PENDIENTE)
        index = self._get(reverse("sitemap_index"))
        actor_sitemap_path = reverse("sitemap_actors", kwargs={"page": 1})
        self.assertIn(f"{PUBLIC_ORIGIN}{actor_sitemap_path}", self._locations(index, "sitemapindex", "sitemap"))
        with override("es"):
            es_actor = approved.get_absolute_url()
        actors_response = self._get(actor_sitemap_path)
        self.assertEqual(
            self._locations(actors_response, "urlset", "url"),
            [f"{PUBLIC_ORIGIN}{approved.get_absolute_url()}", f"{PUBLIC_ORIGIN}{es_actor}"],
        )

    @override_settings(PUBLIC_THUMBNAIL_BASE_URL="https://thumbs.soplax.example")
    def test_video_sitemap_metadata_activates_with_public_thumbnail_origin(self):
        Videos.objects.create(
            nombre="HD Scene",
            descripcion="High definition stream.",
            video="scene.mp4",
            miniatura="upload/Miniaturas/Premium/hd-scene.webp",
            duracion_segundos=610,
            visitas=0,
        )
        response = self._get(reverse("sitemap_videos", kwargs={"page": 1}))
        root = fromstring(response.content)
        video_tags = root.findall(f".//{VIDEO_NS}video")
        self.assertEqual(len(video_tags), 2)
        self.assertEqual(
            video_tags[0].find(f"{VIDEO_NS}thumbnail_loc").text,
            "https://thumbs.soplax.example/upload/Miniaturas/Premium/hd-scene.webp",
        )
        self.assertEqual(video_tags[0].find(f"{VIDEO_NS}family_friendly").text, "no")
        self.assertEqual(video_tags[0].find(f"{VIDEO_NS}duration").text, "610")

    def test_empty_catalog_still_lists_home_and_privacy(self):
        first_page = reverse("sitemap_videos", kwargs={"page": 1})
        self.assertEqual(
            self._locations(self._get(reverse("sitemap_index")), "sitemapindex", "sitemap"),
            [f"{PUBLIC_ORIGIN}{first_page}"],
        )
        self.assertEqual(
            self._locations(self._get(first_page), "urlset", "url"),
            [f"{PUBLIC_ORIGIN}/en/", f"{PUBLIC_ORIGIN}/en/privacy/", f"{PUBLIC_ORIGIN}/es/", f"{PUBLIC_ORIGIN}/es/privacidad/"],
        )
        self.assertEqual(self._get(reverse("sitemap_videos", kwargs={"page": 0})).status_code, 404)
        self.assertEqual(self._get(reverse("sitemap_actors", kwargs={"page": 1})).status_code, 404)

    def test_robots_advertises_sitemap_disallows_internal_routes_and_allows_old_paths(self):
        response = self._get(reverse("robots_txt"))
        body = response.content.decode()
        self.assertIn("User-agent: *\nAllow: /\n", body)
        for rule in ("Disallow: /admin/", "Disallow: /api/", "Disallow: /en/accounts/", "Disallow: /*?search=", "Sitemap: https://soplax.example/sitemap.xml"):
            self.assertIn(rule, body)
        for old_path in ("/play/", "/videos/", "/watch/"):
            self.assertNotIn(f"Disallow: {old_path}", body)
        self.assertEqual(response["Content-Type"].split(";", 1)[0], "text/plain")
