from html.parser import HTMLParser
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from ..models import Videos


class HomeImages(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.preloads = []
        self.images = []
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "link" and attributes.get("rel") == "preload":
            self.preloads.append(attributes)
        elif tag == "img":
            self.images.append(attributes)


class HomeImageLoadingTests(TestCase):
    def create_video(self, thumbnail="upload/Miniaturas/Premium/featured.webp"):
        return Videos.objects.create(
            nombre="Destacado de prueba",
            descripcion="Contenido sintético.",
            video="upload/videos/example.mp4",
            miniatura=thumbnail,
            visitas=0,
        )

    def test_preload_and_visible_images_share_a_single_signed_url(self):
        video = self.create_video()
        # A fresh signature on each call must not split the featured download.
        with patch.object(video.miniatura.storage, "url", side_effect=[
            f"https://media.example/featured.webp?signature={number}&expires=3600"
            for number in range(4)
        ]) as sign:
            response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        sign.assert_called_once_with(video.miniatura.name)
        rendered = HomeImages(response)
        self.assertEqual(len(rendered.preloads), 1)
        preload = rendered.preloads[0]
        self.assertEqual(preload["as"], "image")
        self.assertEqual(preload["fetchpriority"], "high")
        featured_images = [image for image in rendered.images if image.get("src") == preload["href"]]
        self.assertEqual(len(featured_images), 3)  # Poster, backdrop and first card.
        html = response.content.decode()
        self.assertLess(html.index('rel="preload"'), html.index('rel="stylesheet"'))
        self.assertLess(html.index('rel="preload"'), html.index("</head>"))

    def test_search_and_later_pages_do_not_preload_a_featured_image(self):
        Videos.objects.bulk_create([
            Videos(nombre=f"Prueba {number}", video="upload/videos/example.mp4",
                   miniatura=f"upload/thumbnail-{number}.webp", visitas=0)
            for number in range(25)
        ])
        for params in ({"search": "Prueba"}, {"page": 2}):
            with self.subTest(params=params):
                response = self.client.get(reverse("home"), params)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(HomeImages(response).preloads, [])
                self.assertNotContains(response, 'id="hero-title"')

    def test_empty_catalog_and_missing_thumbnail_do_not_preload(self):
        self.assertEqual(HomeImages(self.client.get(reverse("home"))).preloads, [])
        self.create_video(thumbnail="")
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(HomeImages(response).preloads, [])
        self.assertContains(response, "hero__poster--placeholder")
