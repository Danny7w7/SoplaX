from django.contrib.auth import get_user_model
from django.core import signing
from django.test import TestCase, override_settings
from django.urls import reverse
from unittest.mock import patch

from ..models import Actor, Categoria, Postura, Videos
from ..access_gate import PROBE_CONNECT_ORIGINS


@override_settings(
    SFW_ENABLED=False, ADS_ENABLED=True,
    ACCESS_GATE_ENABLED=True,
    DEVTOOLS_GUARD_ENABLED=False,
    HOME_ADS={},
    PLAY_ADS={},
    PREROLL_VAST_URL="",
    PAUSE_AD_VAST_URL="",
    POPUNDER_ENABLED=False,
    PUBLIC_BASE_URL="http://testserver",
)
class BrowserAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.video = Videos.objects.create(
            nombre="Video local de comprobación",
            descripcion="Una descripción de prueba",
            video="upload/videos/local-test.mp4",
            miniatura="upload/Miniaturas/NoPremium/local-test.webp",
            visitas=0,
        )
        cls.video.categorias.add(Categoria.objects.create(nombre="Categoría de prueba"))
        cls.video.actores.add(Actor.objects.create(nombre="Actor de prueba"))
        cls.video.posturas.add(Postura.objects.create(nombre="Etiqueta de prueba"))
        cls.staff = get_user_model().objects.create_user(username="staff-access-test", is_staff=True)
        cls.viewer = get_user_model().objects.create_user(username="viewer-access-test")

    def check_page(self, path=None):
        return self.client.get(path or reverse("home"))

    def assert_full_catalog(self, response):
        self.assertTemplateUsed(response, "index.html")
        self.assertTemplateNotUsed(response, "access_check.html")
        self.assertContains(response, self.video.nombre)
        self.assertContains(response, self.video.descripcion)
        self.assertContains(response, f'src="/media/{self.video.miniatura.name}"')
        self.assertContains(response, f'href="{self.video.get_absolute_url()}"')
        self.assertContains(response, 'data-access-state="pending"')
        self.assertContains(response, 'js/access-check.js" defer')
        self.assertNotContains(response, 'class="access-check" open')
        self.assertNotContains(response, "access-scene")
        self.assertNotIn("Location", response)
        self.assertNotIn("X-Robots-Tag", response)
        self.assertNotContains(response, 'name="robots" content="noindex')

    def test_first_response_contains_complete_server_rendered_catalog(self):
        response = self.check_page()
        self.assert_full_catalog(response)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("Cookie", response["Vary"])
        self.assertNotIn("soplax_access_ok", response.cookies)

    def test_old_missing_invalid_expired_and_negative_cookies_never_withhold_html(self):
        for cookie in (
            "", "allowed", "expired-token",
            signing.dumps({"v": 1, "checked": False}, salt="soplax.browser-grant.v1"),
            signing.dumps({"v": 1, "checked": True}, salt="soplax.browser-grant.v1"),
        ):
            with self.subTest(cookie=cookie):
                self.client.cookies["soplax_access_ok"] = cookie
                self.assert_full_catalog(self.check_page())

    def test_video_first_response_contains_content_tags_metadata_and_media(self):
        response = self.check_page(self.video.get_absolute_url())
        self.assertTemplateUsed(response, "play.html")
        for value in (self.video.nombre, self.video.descripcion, "Categoría de prueba", "Actor de prueba"):
            self.assertContains(response, value)
        self.assertNotContains(response, "Etiqueta de prueba")
        self.assertContains(response, f'<title>{self.video.nombre} · SoplaX</title>')
        self.assertContains(response, f'name="description" content="{self.video.descripcion}"')
        self.assertContains(response, f'rel="canonical" href="http://testserver{self.video.get_absolute_url()}"')
        self.assertContains(response, f'poster="/media/{self.video.miniatura.name}"')
        self.assertContains(response, f'<source src="/media/{self.video.video.name}"')
        self.assertNotContains(response, "data-guarded-")
        self.assertNotIn("Location", response)

    @override_settings(HOME_ADS={"HOME_TOP_BANNER": {"desktop": {"enabled": True, "url": "https://ads.example.test/banner", "format": "728x90"}}})
    def test_ad_zones_and_legal_age_controls_are_preserved(self):
        response = self.check_page()
        self.assertContains(response, 'id="age-gate"')
        self.assertContains(response, "https://ads.example.test/banner")
        self.assertIn("https://ads.example.test", response["Content-Security-Policy"])
        self.assertContains(response, 'data-access-control-url="/static/js/access-check.js"')
        for origin in PROBE_CONNECT_ORIGINS:
            self.assertIn(origin, response["Content-Security-Policy"])

    def test_missing_video_and_invalid_pages_keep_404_search_keeps_noindex(self):
        self.assertEqual(self.check_page("/videos/no-existe-999999/").status_code, 404)
        home = reverse("home")
        for page in ("2", "0", "bad"):
            self.assertEqual(self.check_page(f"{home}?page={page}").status_code, 404)
        search = self.check_page(f"{home}?search=Video")
        self.assertContains(search, '<meta name="robots" content="noindex, follow">')
        self.assertNotContains(search, 'rel="canonical"')
        self.assertContains(search, self.video.nombre)

    @patch("app.views.home_page_size", lambda request: 1)
    def test_pagination_links_and_canonical_are_server_rendered(self):
        Videos.objects.create(nombre="Segundo video", descripcion="Segundo", video="second.mp4", visitas=0)
        url = reverse("home", query={"page": 2})
        response = self.check_page(url)
        self.assertContains(response, f'rel="canonical" href="http://testserver{url}"')
        self.assertContains(response, 'aria-label="Video pages"')

    def test_unsafe_methods_keep_public_views_method_restrictions(self):
        for path in (reverse("home"), self.video.get_absolute_url()):
            for method in ("put", "patch", "delete", "options"):
                with self.subTest(path=path, method=method):
                    self.assertEqual(getattr(self.client, method)(path).status_code, 405)

    def test_active_staff_exemption_is_preserved(self):
        self.client.force_login(self.staff)
        response = self.check_page(self.video.get_absolute_url())
        self.assertNotContains(response, "data-access-guard")
        self.assertContains(response, f'<source src="/media/{self.video.video.name}"')

    def test_regular_members_and_all_user_agents_receive_same_content_and_detector(self):
        for user_agent in ("Mozilla/5.0", "Googlebot/2.1", "bingbot/2.0", ""):
            with self.subTest(user_agent=user_agent):
                self.assert_full_catalog(self.client.get(reverse("home"), HTTP_USER_AGENT=user_agent))
        self.client.force_login(self.viewer)
        self.assert_full_catalog(self.check_page())

    def test_account_recovery_admin_robots_and_sitemaps_remain_accessible(self):
        for name in ("login", "register", "recover", "account_email_sent", "robots_txt", "sitemap_index"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "data-access-guard")
                if response.headers.get("Content-Type", "").startswith("text/html"):
                    self.assertNotIn("https://ads.trafficjunky.net", response["Content-Security-Policy"])
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)

    @override_settings(ACCESS_GATE_ENABLED=False, DEVTOOLS_GUARD_ENABLED=False)
    def test_disabled_checks_preserve_progressive_public_site(self):
        response = self.check_page(self.video.get_absolute_url())
        self.assertNotContains(response, "data-access-guard")
        self.assertContains(response, f'<source src="/media/{self.video.video.name}"')

    @override_settings(ACCESS_GATE_ENABLED=False, DEVTOOLS_GUARD_ENABLED=True)
    def test_devtools_remains_independent_and_poster_is_server_rendered(self):
        self.assertNotContains(self.check_page(), "data-access-guard")
        response = self.check_page(self.video.get_absolute_url())
        self.assertContains(response, 'data-access-check="false"')
        self.assertContains(response, 'data-access-devtools="true"')
        self.assertContains(response, 'data-guarded-src=')
        self.assertContains(response, f'poster="/media/{self.video.miniatura.name}"')
        self.assertNotIn("https://ads.trafficjunky.net", response["Content-Security-Policy"])
