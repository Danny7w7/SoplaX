from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.core.cache import cache

from ..models import Videos


PUBLIC_ORIGIN = "https://soplax.example"
# One desktop feed card: 27 videos + 1 card fill seven rows of four.
FIXTURE_PAGE_SIZE = 27
HOME_ZONE_FIXTURES = {
    "HOME_TOP_BANNER": {
        "desktop": {"enabled": True, "format": "728x90", "url": "https://top-desktop.example/creative"},
        "mobile": {"enabled": True, "format": "300x250", "url": "https://top-mobile.example/creative"},
    },
    "HOME_FEED_AD": {
        "desktop": {"enabled": True, "format": "300x250", "url": "https://desktop.example/creative"},
        "mobile": {"enabled": True, "format": "300x250", "url": "https://mobile.example/creative"},
    },
}


class CatalogMetadata(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.canonical = None
        self.robots = None
        self.links = {}
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        relation = attributes.get("rel")
        if tag == "link" and relation == "canonical":
            self.canonical = attributes.get("href")
        elif tag == "meta" and attributes.get("name") == "robots":
            self.robots = attributes.get("content")
        elif tag == "a" and relation in ("prev", "next"):
            self.links[relation] = attributes["href"]


def desktop_grid_cards(html):
    """Ad cards that take a cell of the desktop grid; mobile-only cards are hidden there."""
    items = html.split('<li class="ad-grid-item')[1:]
    return sum("ad-device--desktop" in item.partition("</li>")[0] for item in items)


@override_settings(
    SFW_ENABLED=False, ADS_ENABLED=True, PUBLIC_BASE_URL=PUBLIC_ORIGIN, HOME_ADS=HOME_ZONE_FIXTURES, PLAY_AD_PREVIEW=False,
    VIDEO_SLIDER_ZONE_ID=0,
)
class CatalogPaginationTests(TestCase):
    def create_videos(self, start, stop, prefix="Video de prueba"):
        return Videos.objects.bulk_create([
            Videos(nombre=f"{prefix} {number}", video="upload/videos/example.mp4", visitas=0)
            for number in range(start, stop)
        ])

    def assert_catalog_ads(self, response, *, top_banner, feed_after=None):
        top_marker = 'data-ad-position="HOME_TOP_BANNER"'
        feed_marker = 'data-ad-position="HOME_FEED_AD"'
        origins = []
        html = response.content.decode()
        grid_ads = 0
        if top_banner:
            self.assertContains(response, top_marker, count=2)
            self.assertContains(response, "css/components/ad-slots.css")
            self.assertContains(response, "js/ad-slots.js")
            desktop_top = html.index(f'{top_marker} data-ad-device="desktop"')
            mobile_top = html.index(f'{top_marker} data-ad-device="mobile"')
            if 'id="hero-title"' in html:
                self.assertLess(html.index('id="hero-title"'), desktop_top)
            self.assertLess(desktop_top, html.index('class="video-card__link"'))
            # On mobile the top banner follows the first video so the catalog starts on the first screen.
            self.assertEqual(html[:mobile_top].count('class="video-card__link"'), 1)
            grid_ads += 1
            origins.extend(("https://top-desktop.example", "https://top-mobile.example"))
        else:
            self.assertNotContains(response, top_marker)

        if feed_after is None:
            self.assertNotContains(response, feed_marker)
        else:
            self.assertContains(response, feed_marker, count=2)
            grid_ads += 1
            before = html.partition(feed_marker)[0]
            self.assertEqual(before.count('class="video-card__link"'), feed_after)
            origins.extend(("https://desktop.example", "https://mobile.example"))

        self.assertEqual(html.count('<li class="ad-grid-item'), grid_ads)
        self.assertNotContains(response, "<iframe")
        frame_sources = " ".join(sorted(origins)) or "'none'"
        self.assertIn(
            f"frame-src {frame_sources}",
            response["Content-Security-Policy"].split("; "),
        )

    def test_catalog_ads_follow_the_number_of_videos_actually_displayed(self):
        home = reverse("home")
        previous_size = 0
        for size, ad_after in ((0, None), (1, None), (5, None), (6, 6), (9, 6), (27, 6), (28, 6)):
            with self.subTest(size=size):
                self.create_videos(previous_size, size)
                response = self.client.get(home)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(response.context["videos"]), min(size, FIXTURE_PAGE_SIZE))
                self.assert_catalog_ads(response, top_banner=size > 0, feed_after=ad_after)
            previous_size = size

        last = self.client.get(home, {"page": 2})
        self.assertEqual(last.status_code, 200)
        self.assertEqual(len(last.context["videos"]), 1)
        self.assert_catalog_ads(last, top_banner=True)

    @patch("app.seo.metadata.connection", new=SimpleNamespace(in_atomic_block=False))
    def test_all_thousand_videos_reachable_through_rendered_links(self):
        # Public requests use autocommit. Warm metadata as in production, without
        # publishing the surrounding TestCase transaction in other tests.
        from ..seo.metadata import load_bundle
        cache.clear()
        load_bundle()
        videos = self.create_videos(0, 1000)
        expected_ids = [video.pk for video in videos]
        seen_ids = []
        home = reverse("home")
        path = home
        pages = -(-1000 // FIXTURE_PAGE_SIZE)
        for number in range(1, pages + 1):
            with self.subTest(page=number):
                with self.assertNumQueries(2):
                    response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                metadata = CatalogMetadata(response)
                self.assertEqual(metadata.canonical, f"{PUBLIC_ORIGIN}{path}")
                self.assertIsNone(metadata.robots)
                page_ids = [video.pk for video in response.context["videos"]]
                self.assertEqual(len(page_ids), FIXTURE_PAGE_SIZE if number < pages else 1000 % FIXTURE_PAGE_SIZE)
                seen_ids.extend(page_ids)
                self.assert_catalog_ads(response, top_banner=True, feed_after=6 if len(page_ids) >= 6 else None)
                if number > 1:
                    previous = home if number == 2 else f"{home}?page={number - 1}"
                    self.assertEqual(metadata.links.get("prev"), previous)
                if number < pages:
                    self.assertEqual(metadata.links.get("next"), f"{home}?page={number + 1}")
                    path = metadata.links["next"]
                else:
                    self.assertNotIn("next", metadata.links)
        self.assertEqual(len(seen_ids), len(expected_ids))
        self.assertCountEqual(seen_ids, expected_ids)

    def test_home_places_newest_videos_at_the_top_and_mixes_most_viewed(self):
        from django.utils import timezone

        older_popular = Videos.objects.create(
            nombre="Popular antiguo", video="upload/videos/p1.mp4", visitas=9000, fecha_publicacion=timezone.now(),
        )
        second_popular = Videos.objects.create(
            nombre="Segundo popular", video="upload/videos/p2.mp4", visitas=5000, fecha_publicacion=timezone.now(),
        )
        mid = [
            Videos.objects.create(nombre=f"Intermedio {idx}", video="upload/videos/m.mp4", visitas=10)
            for idx in range(5)
        ]
        newest = [
            Videos.objects.create(nombre=f"Nuevo {idx}", video="upload/videos/n.mp4", visitas=0)
            for idx in range(5)
        ]
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        ordered = [video.pk for video in response.context["videos"]]
        # Los 4 recién subidos siempre encabezan el inicio aunque un video antiguo se haya actualizado después.
        self.assertEqual(ordered[:4], [newest[4].pk, newest[3].pk, newest[2].pk, newest[1].pk])
        # Luego entra el más visto, seguido de más recientes y el segundo más visto intercalado.
        self.assertEqual(ordered[4], older_popular.pk)
        self.assertEqual(ordered[5], newest[0].pk)
        self.assertEqual(ordered[6], second_popular.pk)
        self.assertEqual(len(ordered), len(set(ordered)))
        self.assertEqual(len(ordered), 2 + len(mid) + len(newest))

    def test_catalog_canonical_normalizes_first_page_and_invalid_pages_are_404(self):
        self.create_videos(0, FIXTURE_PAGE_SIZE + 1)
        home = reverse("home")
        duplicate = self.client.get(home, {"page": 1, "search": ""})
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(CatalogMetadata(duplicate).canonical, f"{PUBLIC_ORIGIN}{home}")
        for page in ("0", "-1", "abc", "3"):
            with self.subTest(page=page):
                response = self.client.get(home, {"page": page})
                self.assertEqual(response.status_code, 404)
                self.assertIn("frame-src 'none'", response["Content-Security-Policy"].split("; "))

    def test_search_retains_query_in_pagination_and_omits_ads_and_indexing(self):
        self.create_videos(0, 25, prefix="Clip & mar")
        query = "Clip & mar"
        home = reverse("home")
        result = self.client.get(home, {"search": query})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(result.context["videos"]), 24)
        self.assert_catalog_ads(result, top_banner=False)
        metadata = CatalogMetadata(result)
        self.assertIsNone(metadata.canonical)
        self.assertIn("noindex", metadata.robots)
        next_url = metadata.links["next"]
        self.assertEqual(parse_qs(urlsplit(next_url).query), {"search": [query], "page": ["2"]})
        second = self.client.get(next_url)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(second.context["videos"]), 1)
        self.assert_catalog_ads(second, top_banner=False)
        self.assertIn("noindex", CatalogMetadata(second).robots)

    def test_catalog_renders_three_distinct_native_feed_zones_across_rows(self):
        from project.ad_zones import DEFAULT_HOME_ADS

        self.create_videos(0, 16)
        with override_settings(HOME_ADS=DEFAULT_HOME_ADS):
            response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        # Three desktop feed cards, plus the mobile top banner after the first video.
        self.assertContains(response, '<li class="ad-grid-item ad-grid-item--card">', count=4)
        self.assertEqual(desktop_grid_cards(html), 3)
        mobile_top = html.index('data-ad-position="HOME_TOP_BANNER" data-ad-device="mobile"')
        self.assertEqual(html[:mobile_top].count('class="video-card__link"'), 1)
        for position, zone_id, expected_videos_before in (
            ("HOME_FEED_AD", "6116096", 6),
            ("HOME_FEED_AD_2", "6125386", 10),
            ("HOME_FEED_AD_3", "6125388", 11),
        ):
            marker = f'data-ad-position="{position}" data-ad-device="desktop"'
            self.assertContains(response, marker, count=1)
            self.assertContains(response, f'data-ad-url="https://a.magsrv.com/iframe.php?idzone={zone_id}"', count=1)
            before = html.partition(marker)[0]
            self.assertEqual(before.count('class="video-card__link"'), expected_videos_before)

    def test_home_page_size_fills_the_last_desktop_row_with_videos(self):
        from project.ad_zones import DEFAULT_HOME_ADS

        self.create_videos(0, 60)
        home = reverse("home")
        cases = (
            ("three feed cards", {"HOME_ADS": DEFAULT_HOME_ADS}, 25, 3),
            ("one feed card", {}, FIXTURE_PAGE_SIZE, 1),
            ("ads off", {"ADS_ENABLED": False}, 24, 0),
        )
        for label, settings_override, page_size, cards in cases:
            with self.subTest(label), override_settings(**settings_override):
                response = self.client.get(home)
                self.assertEqual(len(response.context["videos"]), page_size)
                self.assertEqual(desktop_grid_cards(response.content.decode()), cards)
                self.assertEqual((page_size + cards) % 4, 0)
                second = self.client.get(home, {"page": 2})
                self.assertEqual(second.context["videos"][0].pk, response.context["page"].paginator.object_list[page_size].pk)

        search = self.client.get(home, {"search": "Video de prueba"})
        self.assertEqual(len(search.context["videos"]), 24)
