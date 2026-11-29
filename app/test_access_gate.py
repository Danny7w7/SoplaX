import json
import time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import signing
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .access_gate import CHALLENGE_AGE, CHALLENGE_SALT, COOKIE_NAME, GRANT_AGE, GRANT_SALT
from .models import Videos


@override_settings(
    ACCESS_GATE_ENABLED=True,
    DEVTOOLS_GUARD_ENABLED=True,
    HOME_ADS={},
    PLAY_ADS={},
    SESSION_COOKIE_SECURE=False,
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
        cls.staff = get_user_model().objects.create_user(username="staff-access-test", is_staff=True)
        cls.viewer = get_user_model().objects.create_user(username="viewer-access-test")

    def check_page(self, path=None, client=None):
        return (client or self.client).get(path or reverse("home"))

    def grant(self, client=None):
        client = client or self.client
        shell = self.check_page(client=client)
        challenge = shell.context["browser_access_guard"]["challenge"]
        return client.post(
            reverse("browser_access_verify"),
            data=json.dumps({"challenge": challenge, "allowed": True}),
            content_type="application/json",
        )

    def test_first_request_serves_only_lightweight_shell_without_catalog_queries(self):
        with self.assertNumQueries(0):
            response = self.check_page()
        self.assertTemplateUsed(response, "access_check.html")
        self.assertContains(response, "Comprobando el acceso")
        self.assertNotContains(response, self.video.nombre)
        self.assertNotContains(response, self.video.video.name)
        self.assertNotContains(response, self.video.miniatura.name)
        self.assertNotContains(response, "<iframe")
        self.assertNotContains(response, "<video")
        self.assertNotContains(response, "iframe.php")
        self.assertNotContains(response, "idzone=")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("Cookie", response["Vary"])
        self.assertNotIn("X-Robots-Tag", response)
        self.assertNotContains(response, 'name="robots" content="noindex')
        self.assertIn("frame-src 'none'", response["Content-Security-Policy"])
        self.assertIn("connect-src 'self' https://a.magsrv.com", response["Content-Security-Policy"])
        self.assertContains(response, 'data-access-network-url="https://a.magsrv.com/"')

    def test_direct_video_and_legacy_paths_do_not_run_play_or_increment_visits(self):
        paths = (self.video.get_absolute_url(), reverse("play", args=[self.video.pk]), f"/play/{self.video.pk}")
        for path in paths:
            with self.subTest(path=path), self.assertNumQueries(1):
                response = self.check_page(path)
                self.assertTemplateUsed(response, "access_check.html")
                self.assertNotContains(response, self.video.video.name)
                self.assertContains(response, f'<title>{self.video.nombre} · SoplaX</title>')
                self.assertContains(response, f'href="http://testserver{self.video.get_absolute_url()}"')
        self.video.refresh_from_db()
        self.assertEqual(self.video.visitas, 0)

    def test_missing_video_keeps_404_and_internal_search_keeps_noindex(self):
        self.assertEqual(self.client.get("/videos/no-existe-999999/").status_code, 404)
        search = self.check_page("/?search=una+consulta")
        self.assertContains(search, '<meta name="robots" content="noindex, follow">')
        self.assertNotContains(search, 'rel="canonical"')
        self.assertContains(self.check_page("/?page=2"), 'href="http://testserver/?page=2"')

    def test_unsafe_methods_cannot_bypass_first_visit_check(self):
        for path in (reverse("home"), self.video.get_absolute_url()):
            for method in ("post", "put", "patch", "delete", "options"):
                with self.subTest(path=path, method=method), self.assertNumQueries(0):
                    response = getattr(self.client, method)(path)
                    self.assertEqual(response.status_code, 403)
                    self.assertNotContains(response, self.video.video.name, status_code=403)
        self.video.refresh_from_db()
        self.assertEqual(self.video.visitas, 0)

    def test_valid_check_issues_short_httponly_grant_and_preserves_existing_public_view(self):
        response = self.grant()
        self.assertEqual(response.status_code, 204)
        cookie = response.cookies[COOKIE_NAME]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(cookie["max-age"], GRANT_AGE)
        self.assertEqual(signing.loads(cookie.value, salt=GRANT_SALT), {"v": 1, "checked": True})
        catalog = self.check_page()
        self.assertTemplateUsed(catalog, "index.html")
        self.assertContains(catalog, self.video.nombre)
        self.assertContains(catalog, 'data-access-mode="monitor"')
        playback = self.check_page(self.video.get_absolute_url())
        self.assertContains(playback, f'data-guarded-src="/media/{self.video.video.name}"')
        self.assertNotContains(playback, f'<source src="/media/{self.video.video.name}"')
        self.assertContains(playback, 'preload="none"')
        self.video.refresh_from_db()
        self.assertEqual(self.video.visitas, 1)

    @override_settings(SESSION_COOKIE_SECURE=True)
    def test_production_cookie_is_secure(self):
        self.assertTrue(self.grant().cookies[COOKIE_NAME]["secure"])

    def test_forged_cookie_does_not_unlock_catalog(self):
        self.client.cookies[COOKIE_NAME] = "allowed"
        self.assertTemplateUsed(self.check_page(), "access_check.html")
        self.client.cookies[COOKIE_NAME] = signing.dumps({"v": 1, "checked": False}, salt=GRANT_SALT)
        self.assertTemplateUsed(self.check_page(), "access_check.html")

    def test_expired_grant_requires_another_check(self):
        self.grant()
        with patch("django.core.signing.time.time", return_value=time.time() + GRANT_AGE + 2):
            self.assertTemplateUsed(self.check_page(), "access_check.html")

    def test_challenge_is_required_signed_and_short_lived(self):
        challenge = self.check_page().context["browser_access_guard"]["challenge"]
        valid_payload = {"challenge": challenge, "allowed": True}
        payloads = (
            {"allowed": True},
            {"challenge": "inventado", "allowed": True},
            {"challenge": {":": "bad-type"}, "allowed": True},
            {"challenge": 1, "allowed": True},
            {"challenge": signing.dumps({"v": 1}, salt=CHALLENGE_SALT), "allowed": True},
            {"challenge": challenge, "allowed": "true"},
            {"challenge": challenge, "allowed": 1},
            [],
            None,
        )
        for payload in payloads:
            with self.subTest(payload=payload):
                response = self.client.post(reverse("browser_access_verify"), json.dumps(payload), content_type="application/json")
                self.assertEqual(response.status_code, 400)
                self.assertNotIn(COOKIE_NAME, response.cookies)
        with patch("django.core.signing.time.time", return_value=time.time() + CHALLENGE_AGE + 2):
            response = self.client.post(reverse("browser_access_verify"), json.dumps(valid_payload), content_type="application/json")
        self.assertEqual(response.status_code, 400)

    def test_oversized_or_invalid_json_cannot_mint_a_grant(self):
        for body in ("{", "x" * 2049):
            response = self.client.post(reverse("browser_access_verify"), body, content_type="application/json")
            self.assertEqual(response.status_code, 400)
            self.assertNotIn(COOKIE_NAME, response.cookies)

    def test_csrf_is_mandatory_and_cross_origin_cannot_mint_grant(self):
        strict = Client(enforce_csrf_checks=True)
        response = strict.get(reverse("home"))
        challenge = response.context["browser_access_guard"]["challenge"]
        payload = json.dumps({"challenge": challenge, "allowed": True})
        url = reverse("browser_access_verify")
        self.assertEqual(strict.post(url, payload, content_type="application/json").status_code, 403)
        csrf = strict.cookies["csrftoken"].value
        self.assertEqual(strict.post(url, payload, content_type="application/json", HTTP_X_CSRFTOKEN=csrf, HTTP_ORIGIN="https://other.example").status_code, 403)
        self.assertEqual(strict.post(url, payload, content_type="application/json", HTTP_X_CSRFTOKEN=csrf).status_code, 204)

    def test_blocked_client_can_revoke_grant_even_after_challenge_expires(self):
        self.grant()
        response = self.client.post(
            reverse("browser_access_verify"), json.dumps({"allowed": False}), content_type="application/json"
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.cookies[COOKIE_NAME]["max-age"], 0)
        self.assertTemplateUsed(self.check_page(), "access_check.html")

    def test_endpoint_is_post_only(self):
        self.assertEqual(self.client.get(reverse("browser_access_verify")).status_code, 405)

    def test_active_staff_can_debug_public_pages_and_manage_without_gate(self):
        self.client.force_login(self.staff)
        playback = self.check_page(self.video.get_absolute_url())
        self.assertTemplateUsed(playback, "play.html")
        self.assertNotContains(playback, "data-access-guard")
        self.assertContains(playback, f'<source src="/media/{self.video.video.name}"')

    def test_regular_member_is_not_exempt(self):
        self.client.force_login(self.viewer)
        self.assertTemplateUsed(self.check_page(), "access_check.html")

    def test_user_agent_cannot_bypass_gate(self):
        response = self.client.get(reverse("home"), HTTP_USER_AGENT="Googlebot/2.1")
        self.assertTemplateUsed(response, "access_check.html")

    def test_account_recovery_admin_robots_and_sitemaps_remain_accessible(self):
        for name in ("login", "register", "recover", "account_email_sent", "robots_txt", "sitemap_index"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "data-access-guard")
                if response.headers.get("Content-Type", "").startswith("text/html"):
                    self.assertIn("connect-src 'self'", response["Content-Security-Policy"])
                    self.assertNotIn("connect-src 'self' https://a.magsrv.com", response["Content-Security-Policy"])
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)

    @override_settings(ACCESS_GATE_ENABLED=False, DEVTOOLS_GUARD_ENABLED=False)
    def test_disabled_checks_preserve_progressive_public_site(self):
        response = self.check_page(self.video.get_absolute_url())
        self.assertNotContains(response, "data-access-guard")
        self.assertContains(response, f'<source src="/media/{self.video.video.name}"')
        self.assertEqual(self.client.post(reverse("browser_access_verify")).status_code, 404)

    @override_settings(ACCESS_GATE_ENABLED=False, DEVTOOLS_GUARD_ENABLED=True)
    def test_devtools_can_be_enabled_independently_on_video_only(self):
        self.assertNotContains(self.check_page(), "data-access-guard")
        playback = self.check_page(self.video.get_absolute_url())
        self.assertContains(playback, 'data-access-check="false"')
        self.assertContains(playback, 'data-access-devtools="true"')
        self.assertContains(playback, 'data-guarded-src=')

    @override_settings(ACCESS_GATE_ENABLED=True, DEVTOOLS_GUARD_ENABLED=False)
    def test_adblock_check_can_be_enabled_without_devtools_detection(self):
        self.grant()
        playback = self.check_page(self.video.get_absolute_url())
        self.assertContains(playback, 'data-access-devtools="false"')
        self.assertContains(playback, 'data-access-check="true"')
