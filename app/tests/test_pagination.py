from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from ..models import Videos
from ..pagination import page_numbers, url_for_page


class PageLinks(HTMLParser):
    """Números de página, página actual y campos del formulario de salto."""

    def __init__(self, html):
        super().__init__()
        self.pages = {}
        self.current = None
        self.jump = None
        self.hidden = {}
        self._href = None
        self._is_current = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "a" and "pagination__page" in (attributes.get("class") or ""):
            self._href = attributes["href"]
            self._is_current = attributes.get("aria-current") == "page"
        elif tag == "form" and attributes.get("class") == "pagination__jump":
            self.jump = attributes
        elif tag == "input" and self.jump is not None:
            if attributes.get("type") == "hidden":
                self.hidden[attributes["name"]] = attributes["value"]
            elif attributes.get("name") == "page":
                self.jump["max"] = attributes.get("max")

    def handle_data(self, data):
        if self._href and data.strip().isdigit():
            number = int(data.strip())
            self.pages[number] = self._href
            if self._is_current:
                self.current = number

    def handle_endtag(self, tag):
        if tag == "a":
            self._href = None


class PageNumbersTests(SimpleTestCase):
    def test_window_keeps_first_last_and_neighbours(self):
        self.assertEqual(page_numbers(1, 1), [1])
        self.assertEqual(page_numbers(1, 3), [1, 2, 3])
        self.assertEqual(page_numbers(1, 10), [1, 2, 3, None, 10])
        self.assertEqual(page_numbers(6, 10), [1, None, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual(page_numbers(10, 10), [1, None, 8, 9, 10])

    def test_single_page_gap_shows_the_page_instead_of_an_ellipsis(self):
        self.assertEqual(page_numbers(4, 7), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(page_numbers(5, 9), list(range(1, 10)))

    def test_url_keeps_other_parameters_and_drops_page_one(self):
        self.assertEqual(url_for_page("/es/?search=a+b&page=3", 1), "/es/?search=a+b")
        self.assertEqual(url_for_page("/es/?search=a+b", 6), "/es/?search=a+b&page=6")
        self.assertEqual(url_for_page("/es/videos/", 2), "/es/videos/?page=2")


@override_settings(SFW_ENABLED=False, ADS_ENABLED=False, VIDEO_SLIDER_ZONE_ID=0, PLAY_AD_PREVIEW=False)
class PublicPaginationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Videos.objects.bulk_create([
            Videos(nombre=f"Clip {number}", video="upload/videos/example.mp4", visitas=0)
            for number in range(24 * 9 + 1)
        ])

    def test_catalog_links_to_distant_pages_and_offers_a_jump(self):
        home = reverse("home")
        links = PageLinks(self.client.get(home).content.decode())
        self.assertEqual(links.current, 1)
        self.assertEqual(sorted(links.pages), [1, 2, 3, 10])
        self.assertEqual(links.pages[1], home)
        self.assertEqual(links.pages[3], f"{home}?page=3")
        self.assertEqual(links.jump["action"], home)
        self.assertEqual(links.jump["max"], "10")
        self.assertEqual(links.hidden, {})

        response = self.client.get(home, {"page": 6})
        self.assertEqual(response.status_code, 200)
        links = PageLinks(response.content.decode())
        self.assertEqual(links.current, 6)
        self.assertEqual(sorted(links.pages), [1, 4, 5, 6, 7, 8, 9, 10])

    def test_search_keeps_its_query_in_page_links_and_jump(self):
        home = reverse("home")
        links = PageLinks(self.client.get(home, {"search": "Clip"}).content.decode())
        self.assertEqual(parse_qs(urlsplit(links.pages[3]).query), {"search": ["Clip"], "page": ["3"]})
        self.assertEqual(links.hidden, {"search": "Clip"})


class StudioPaginationTests(TestCase):
    def test_studio_list_renders_page_numbers(self):
        user = get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        self.client.force_login(user)
        Videos.objects.bulk_create([
            Videos(nombre=f"Clip {number}", video="upload/videos/example.mp4", visitas=0)
            for number in range(300)
        ])
        response = self.client.get(reverse("video_manager"), {"page": 2})
        self.assertEqual(response.status_code, 200)
        links = PageLinks(response.content.decode())
        self.assertEqual(links.current, 2)
        self.assertIn(1, links.pages)
        self.assertIn(3, links.pages)
