from django.test import TestCase, override_settings
from django.urls import reverse

from ..models import Usuario, Videos
from .test_helpers import AnalyticsConsentMixin


@override_settings(
    SFW_ENABLED=False, ADS_ENABLED=True,
    GOOGLE_TAG_MANAGER_ENABLED=True,
    ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False,
    HOME_ADS={},
    PLAY_ADS={},
    PREROLL_VAST_URL="",
    PAUSE_AD_VAST_URL="",
    POPUNDER_ENABLED=False,
)
class GoogleTagManagerTests(AnalyticsConsentMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.video = Videos.objects.create(
            nombre="Video de prueba", video="qa/clip.mp4", miniatura="qa/thumb.webp", visitas=0,
        )

    def test_catalog_search_and_video_load_consent_checked_loader_with_its_csp_permissions(self):
        for url in (reverse("home"), reverse("home") + "?search=prueba", self.video.get_absolute_url()):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'src="/static/js/google-tag-manager.js" defer', count=1)
                self.assertNotContains(response, 'src="https://www.googletagmanager.com/')
                markup = response.content.decode()
                self.assertLess(markup.index("js/cookie-consent.js"), markup.index("js/google-tag-manager.js"))
                policy = response["Content-Security-Policy"].split("; ")
                self.assertIn("script-src 'self' https://static.cloudflareinsights.com https://www.googletagmanager.com", policy)
                self.assertIn("img-src 'self' data: https://www.googletagmanager.com https://*.google-analytics.com", policy)
                self.assertIn(
                    "connect-src 'self' https://cloudflareinsights.com https://www.googletagmanager.com https://*.google-analytics.com https://*.google.com",
                    policy,
                )
                self.assertIn("frame-ancestors 'none'", policy)

    @override_settings(GOOGLE_TAG_MANAGER_ENABLED=False)
    def test_disabled_analytics_loads_no_scripts_and_keeps_the_original_policy(self):
        for url in (reverse("home"), self.video.get_absolute_url()):
            response = self.client.get(url)
            self.assertNotContains(response, "google-tag-manager.js")
            self.assertNotContains(response, "googletagmanager.com")
            policy = response["Content-Security-Policy"]
            self.assertNotIn("google", policy)
            self.assertIn("script-src 'self' https://static.cloudflareinsights.com", policy.split("; "))

    def test_accounts_admin_errors_and_ad_documents_do_not_load_analytics(self):
        urls = (
            reverse("login"), reverse("register"), reverse("recover"),
            reverse("password_reset_confirm", kwargs={"uidb64": "MQ", "token": "invalid-token"}),
            reverse("admin:login"), reverse("preroll_ad"), reverse("pause_ad"), "/missing-page/",
        )
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertNotIn(b"googletagmanager.com", response.content)
                self.assertNotIn(b"google-tag-manager.js", response.content)
                self.assertNotIn("googletagmanager.com", response.get("Content-Security-Policy", ""))

    def test_staff_visits_do_not_load_analytics_in_public_pages_or_studio(self):
        user = Usuario.objects.create_user(
            username="analytics-staff", email="analytics-staff@example.com", is_staff=True, is_superuser=True,
        )
        self.client.force_login(user)
        for url in (reverse("home"), self.video.get_absolute_url(), reverse("studio_dashboard")):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(b"googletagmanager.com", response.content)
            self.assertNotIn("googletagmanager.com", response["Content-Security-Policy"])

    @override_settings(VIDEO_SLIDER_ZONE_ID=0, HOME_ADS={
        "HOME_TOP_BANNER": {
            "desktop": {"enabled": True, "format": "728x90", "url": "https://ads.example/creative"},
        },
    })
    def test_analytics_preserves_ad_frames_without_allowing_advertiser_scripts(self):
        response = self.client.get(reverse("home"))
        policy = response["Content-Security-Policy"].split("; ")
        self.assertIn("frame-src https://ads.example https://www.googletagmanager.com", policy)
        self.assertIn("script-src 'self' https://static.cloudflareinsights.com https://www.googletagmanager.com", policy)

    @override_settings(GOOGLE_TAG_MANAGER_ENABLED=False)
    def test_cloudflare_beacon_is_allowed_on_every_html_page(self):
        for url in (reverse("home"), self.video.get_absolute_url(), reverse("login"), "/missing-page/"):
            with self.subTest(url=url):
                policy = self.client.get(url)["Content-Security-Policy"].split("; ")
                self.assertIn("script-src 'self' https://static.cloudflareinsights.com", policy)
                self.assertIn("connect-src 'self' https://cloudflareinsights.com", policy)

    def test_robots_and_sitemaps_keep_their_content_types_without_an_html_policy(self):
        for url in (reverse("robots_txt"), reverse("sitemap_index")):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("Content-Security-Policy", response)
            self.assertNotIn(b"googletagmanager.com", response.content)
