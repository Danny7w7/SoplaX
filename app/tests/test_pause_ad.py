from django.test import TestCase, override_settings
from django.urls import reverse

from ..models import Usuario, Videos


VAST_URL = "https://s.magsrv.com/v1/vast.php?idz=6116484"


@override_settings(SFW_ENABLED=False, ADS_ENABLED=True, ACCESS_GATE_ENABLED=False, DEVTOOLS_GUARD_ENABLED=False, PREROLL_VAST_URL="", PAUSE_AD_VAST_URL=VAST_URL, PLAY_AD_PREVIEW=False, PLAY_ADS={}, HOME_ADS={})
class PauseAdTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.video = Videos.objects.create(nombre="Prueba de pausa", video="qa/video.mp4", visitas=0)

    def test_playback_page_embeds_only_the_local_frame(self):
        page = self.client.get(self.video.get_absolute_url())
        self.assertContains(page, f'data-pause-ad-frame="{reverse("pause_ad")}"')
        self.assertContains(page, "js/pause-ad.js")
        self.assertNotContains(page, VAST_URL)
        self.assertIn("frame-src 'self'", page["Content-Security-Policy"].split("; "))
        self.assertIn("connect-src 'self' https://cloudflareinsights.com", page["Content-Security-Policy"].split("; "))

        frame = self.client.get(reverse("pause_ad"))
        self.assertContains(frame, VAST_URL)
        self.assertNotContains(frame, "pause-ad__close")
        self.assertNotContains(frame, "<button")
        self.assertEqual(frame["X-Frame-Options"], "SAMEORIGIN")
        policy = frame["Content-Security-Policy"].split("; ")
        self.assertIn("script-src 'self'", policy)
        self.assertIn("img-src https:", policy)
        self.assertIn("media-src 'none'", policy)
        self.assertNotIn("cloudflareinsights.com", frame["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'self'", policy)

    @override_settings(ACCESS_GATE_ENABLED=True)
    def test_first_visit_with_access_check_preserves_pause_ad(self):
        page = self.client.get(self.video.get_absolute_url())
        self.assertTemplateUsed(page, "play.html")
        self.assertContains(page, 'data-access-state="pending"')
        self.assertContains(page, f'data-pause-ad-frame="{reverse("pause_ad")}"')
        self.assertContains(page, "js/pause-ad.js")
        self.assertNotContains(page, VAST_URL)

    def test_empty_or_invalid_url_disables_the_ad(self):
        for url in ("", "http://ads.example/vast", "https://127.0.0.1/vast"):
            with self.subTest(url=url), override_settings(PAUSE_AD_VAST_URL=url):
                self.assertEqual(self.client.get(reverse("pause_ad")).status_code, 404)
                self.assertNotContains(self.client.get(self.video.get_absolute_url()), "data-pause-ad-frame")

    def test_authenticated_members_do_not_receive_pause_ad(self):
        member = Usuario.objects.create_user(username="pause-member", email="pause-member@example.com")
        self.client.force_login(member)
        page = self.client.get(self.video.get_absolute_url())
        self.assertNotContains(page, "data-pause-ad-frame")
        self.assertNotContains(page, "js/pause-ad.js")
        self.assertEqual(self.client.get(reverse("pause_ad")).status_code, 404)
