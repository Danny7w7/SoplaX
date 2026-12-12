from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from ..models import Videos
from ..preroll import preroll_enabled


VAST_URL = "https://s.magsrv.com/v1/vast.php?idz=6116126"


@override_settings(SFW_ENABLED=False, ADS_ENABLED=True, PREROLL_VAST_URL=VAST_URL, PLAY_AD_PREVIEW=False)
class PrerollConfigurationTests(SimpleTestCase):
    def test_public_vast_url_enables_preroll_without_database_or_remote_requests(self):
        self.assertTrue(preroll_enabled())
        response = self.client.get(reverse("preroll_ad"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, VAST_URL)
        self.assertContains(response, 'preload="none"')
        self.assertContains(response, '<div class="preroll__heading" hidden>')
        self.assertContains(response, 'data-ad-skip type="button" disabled hidden')
        self.assertEqual(response["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(response["Referrer-Policy"], "strict-origin-when-cross-origin")
        self.assertIn("noindex", response["X-Robots-Tag"])
        policy = response["Content-Security-Policy"].split("; ")
        self.assertIn("frame-ancestors 'self'", policy)
        self.assertIn("script-src 'self'", policy)
        self.assertIn("media-src https:", policy)
        self.assertIn("connect-src https:", policy)
        self.assertIn("frame-src 'none'", policy)

    def test_disabled_preview_or_invalid_configuration_serves_no_ad_document(self):
        for url in ("", "http://ads.example/vast", "https://127.0.0.1/vast", "javascript:alert(1)"):
            with self.subTest(url=url), override_settings(PREROLL_VAST_URL=url):
                self.assertFalse(preroll_enabled())
                self.assertEqual(self.client.get(reverse("preroll_ad")).status_code, 404)
        with override_settings(PLAY_AD_PREVIEW=True):
            self.assertFalse(preroll_enabled())
            self.assertEqual(self.client.get(reverse("preroll_ad")).status_code, 404)


@override_settings(SFW_ENABLED=False, ADS_ENABLED=True, ACCESS_GATE_ENABLED=False, DEVTOOLS_GUARD_ENABLED=False, PREROLL_VAST_URL=VAST_URL, PAUSE_AD_VAST_URL="", PLAY_AD_PREVIEW=False, PLAY_ADS={}, HOME_ADS={}, VIDEO_SLIDER_ZONE_ID=0)
class PrerollPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.video = Videos.objects.create(nombre="Prueba de pre-roll", video="qa/video.mp4", visitas=0)

    def test_only_playback_page_allows_the_local_frame_and_loads_the_controller(self):
        response = self.client.get(self.video.get_absolute_url())
        self.assertContains(response, f'data-preroll-frame="{reverse("preroll_ad")}"')
        self.assertContains(response, "player__preroll-loader")
        self.assertContains(response, "js/preroll.js")
        self.assertNotContains(response, VAST_URL)
        policy = response["Content-Security-Policy"].split("; ")
        self.assertIn("frame-src 'self'", policy)
        self.assertIn("connect-src 'self' https://cloudflareinsights.com", policy)
        self.assertNotIn("media-src https:", policy)
        for route in ("home", "login"):
            response = self.client.get(reverse(route))
            self.assertNotContains(response, "js/preroll.js")
            self.assertIn("frame-src 'none'", response["Content-Security-Policy"].split("; "))

    @override_settings(PREROLL_VAST_URL="")
    def test_disabled_preroll_preserves_original_player(self):
        response = self.client.get(self.video.get_absolute_url())
        self.assertNotContains(response, "data-preroll-frame")
        self.assertNotContains(response, "js/preroll.js")
        self.assertContains(response, 'id="my-video"')
        self.assertIn("frame-src 'none'", response["Content-Security-Policy"].split("; "))

    @override_settings(ACCESS_GATE_ENABLED=True)
    def test_first_visit_with_access_check_preserves_local_preroll_controller(self):
        response = self.client.get(self.video.get_absolute_url())
        self.assertTemplateUsed(response, "play.html")
        self.assertContains(response, 'data-access-state="pending"')
        self.assertContains(response, f'data-preroll-frame="{reverse("preroll_ad")}"')
        self.assertContains(response, "player__preroll-loader")
        self.assertContains(response, "js/preroll.js")
        self.assertNotContains(response, VAST_URL)
        self.assertIn("frame-src 'self'", response["Content-Security-Policy"].split("; "))
