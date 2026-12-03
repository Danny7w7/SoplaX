import json
import os
import subprocess
import sys
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .models import Usuario, Videos
from .play_ads import get_home_ad_layout, get_play_ad_layout
from .sfw import COOKIE_MAX_AGE, COOKIE_NAME, sfw_active, sfw_available


class EnvironmentSwitchTests(SimpleTestCase):
    def settings_values(self, environment, **switches):
        # Import configuration only: no Django setup or connection to any service.
        environ = {**os.environ, **{
            "PYTHON_DOTENV_DISABLED": "1", "DJANGO_ENV": environment,
            "DJANGO_SECRET_KEY": "sfw-synthetic-config-only-" * 3,
            "DJANGO_ALLOWED_HOSTS": "qa.example.test", "DJANGO_PUBLIC_BASE_URL": "https://qa.example.test",
            "DJANGO_USE_S3": "0", "SOPLAX_MEDIA_STORAGE": "s3",
            "AWS_STORAGE_BUCKET_NAME": "sfw-synthetic-bucket", "AWS_S3_REGION_NAME": "us-east-1",
            "DB_NAME": "synthetic", "DB_USER": "synthetic", "DB_PASSWORD": "synthetic", "DB_HOST": "db.example.invalid",
            "EMAIL_HOST": "mail.example.invalid", "EMAIL_HOST_USER": "qa@example.test", "EMAIL_HOST_PASSWORD": "synthetic",
            "REDIS_URL": "redis://redis.example.invalid:6379/0",
        }}
        for name in ("SOPLAX_SFW_ENABLED", "SOPLAX_ADS_ENABLED"):
            environ.pop(name, None)
        environ.update(switches)
        result = subprocess.run(
            [sys.executable, "-c", "import json; from project import settings as s; print(json.dumps([s.SFW_ENABLED, s.ADS_ENABLED]))"],
            env=environ, check=True, capture_output=True, text=True,
        )
        return json.loads(result.stdout)

    def test_defaults_and_explicit_switches_in_both_environments(self):
        self.assertEqual(self.settings_values("development"), [True, False])
        self.assertEqual(self.settings_values("production"), [True, True])
        for environment in ("development", "production"):
            self.assertEqual(self.settings_values(environment, SOPLAX_SFW_ENABLED="0", SOPLAX_ADS_ENABLED="0"), [False, False])
            self.assertEqual(self.settings_values(environment, SOPLAX_SFW_ENABLED="1", SOPLAX_ADS_ENABLED="1"), [True, True])


@override_settings(SFW_ENABLED=True)
class SfwPolicyTests(SimpleTestCase):
    def request(self):
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        return request

    @override_settings(DEVELOPMENT=True)
    def test_local_is_protected_without_login_and_invalid_cookies_fail_closed(self):
        request = self.request()
        self.assertTrue(sfw_available(request))
        for preference in (None, "", "invalid", "false", "1"):
            request.COOKIES = {} if preference is None else {COOKIE_NAME: preference}
            self.assertTrue(sfw_active(request))
        request.COOKIES[COOKIE_NAME] = "0"
        self.assertFalse(sfw_active(request))

    @override_settings(DEVELOPMENT=False)
    def test_production_is_available_only_to_active_authenticated_staff(self):
        for authenticated, active, staff in ((False, True, True), (True, False, True), (True, True, False), (True, True, True)):
            request = RequestFactory().get("/")
            request.user = SimpleNamespace(is_authenticated=authenticated, is_active=active, is_staff=staff)
            self.assertEqual(sfw_active(request), authenticated and active and staff)

    @override_settings(DEVELOPMENT=True, SFW_ENABLED=False)
    def test_environment_switch_overrides_saved_preference(self):
        request = self.request()
        request.COOKIES[COOKIE_NAME] = "1"
        self.assertFalse(sfw_active(request))
        self.assertFalse(sfw_available(request))

    @override_settings(ADS_ENABLED=False, PLAY_AD_PREVIEW=True)
    def test_general_ads_switch_also_suppresses_preview_layouts(self):
        self.assertFalse(get_home_ad_layout(24).origins)
        self.assertFalse(get_home_ad_layout(24).top_slots)
        self.assertFalse(get_play_ad_layout(24).bottom_slots)


AD = {"desktop": {"enabled": True, "format": "728x90", "url": "https://ads.example/creative"}}


@override_settings(
    DEVELOPMENT=True, SFW_ENABLED=True, ADS_ENABLED=True, PLAY_AD_PREVIEW=False,
    HOME_ADS={"HOME_TOP_BANNER": AD}, PLAY_ADS={"PLAY_TOP_BANNER": AD},
    PREROLL_VAST_URL="https://ads.example/preroll", PAUSE_AD_VAST_URL="https://ads.example/pause",
    POPUNDER_ENABLED=True, POPUNDER_PREVIEW=False, ACCESS_GATE_ENABLED=False, DEVTOOLS_GUARD_ENABLED=False,
)
class SfwPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.video = Videos.objects.create(
            nombre="Contenido sintético", descripcion="Descripción de prueba", visitas=0,
            video="qa/video.mp4", miniatura="qa/thumb.webp", preview="qa/preview.mp4",
        )
        Videos.objects.create(nombre="Recomendado", visitas=0, video="qa/second.mp4", preview="qa/second-preview.mp4")
        cls.staff = Usuario.objects.create_superuser(username="sfw-staff", email="sfw@example.test", password=None)
        cls.viewer = Usuario.objects.create_user(username="sfw-viewer")

    def test_initial_catalog_has_protection_and_no_preview_or_ad_configuration(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, 'data-sfw="true"')
        self.assertContains(response, 'class="sfw-on ')
        self.assertContains(response, 'aria-pressed="true"')
        self.assertContains(response, 'src="/media/qa/thumb.webp"')
        for value in ("data-preview-src", "data-ad-url", "js/ad-slots.js", "js/popunder.js", "ads.example"):
            self.assertNotContains(response, value)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("Cookie", response["Vary"])

    def test_protected_playback_has_no_video_sources_counting_or_recommended_previews(self):
        response = self.client.get(self.video.get_absolute_url())
        self.assertContains(response, "Modo SFW activado")
        self.assertContains(response, self.video.descripcion)
        for value in ("<video", "<source", "qa/video.mp4", "data-preview-src", "data-ad-url", "js/play.js", "js/reproducciones.js", "data-reproduccion"):
            self.assertNotContains(response, value)
        for name in ("preroll_ad", "pause_ad"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 404)

    def test_cookie_toggle_preserves_query_and_restores_player_and_ads(self):
        target = "/?search=Contenido&page=1"
        response = self.client.post(reverse("set_sfw"), {"enabled": "0", "next": target})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response["Location"], target)
        cookie = response.cookies[COOKIE_NAME]
        self.assertEqual(cookie["max-age"], COOKIE_MAX_AGE)
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertFalse(cookie["secure"])
        page = self.client.get(self.video.get_absolute_url())
        self.assertContains(page, '<source src="/media/qa/video.mp4"')
        self.assertContains(page, 'data-preview-src="/media/qa/second-preview.mp4"')
        self.assertContains(page, 'data-ad-url="https://ads.example/creative"')
        self.assertContains(page, 'aria-pressed="false"')
        self.assertEqual(self.client.get(reverse("preroll_ad")).status_code, 200)
        self.assertEqual(self.client.get(reverse("pause_ad")).status_code, 200)
        self.client.post(reverse("set_sfw"), {"enabled": "1"})
        self.assertNotContains(self.client.get(self.video.get_absolute_url()), "<video")

    def test_invalid_methods_values_and_external_redirects(self):
        url = reverse("set_sfw")
        self.assertEqual(self.client.get(url).status_code, 405)
        for value in (None, "true", "", "2"):
            self.assertEqual(self.client.post(url, {} if value is None else {"enabled": value}).status_code, 400)
        for target in ("https://evil.example/", "//evil.example/", "\\\\evil.example/", "javascript:alert(1)"):
            response = self.client.post(url, {"enabled": "1", "next": target})
            self.assertEqual(response["Location"], reverse("home"))
        response = self.client.post(url, {"enabled": "1", "next": " \r\n/?search=paisaje "})
        self.assertEqual(response["Location"], "/?search=paisaje")
        response = self.client.post(url, {"enabled": "1", "next": "/?search=montaña"})
        self.assertEqual(response["Location"], "/?search=monta%C3%B1a")

    def test_preference_endpoint_requires_csrf(self):
        self.assertEqual(Client(enforce_csrf_checks=True).post(reverse("set_sfw"), {"enabled": "0"}).status_code, 403)

    @override_settings(DEVELOPMENT=False)
    def test_production_viewers_ignore_cookie_and_staff_start_protected(self):
        self.client.cookies[COOKIE_NAME] = "1"
        for user in (None, self.viewer):
            if user:
                self.client.force_login(user)
            page = self.client.get(self.video.get_absolute_url())
            self.assertContains(page, "<video")
            self.assertNotContains(page, "data-sfw-toggle")
            self.assertEqual(self.client.post(reverse("set_sfw"), {"enabled": "0"}).status_code, 403)
        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get(self.video.get_absolute_url()), "<video")
        response = self.client.post(reverse("set_sfw"), {"enabled": "0"})
        self.assertTrue(response.cookies[COOKIE_NAME]["secure"])

    @override_settings(SFW_ENABLED=False)
    def test_disabled_feature_removes_control_and_protection(self):
        self.client.cookies[COOKIE_NAME] = "1"
        response = self.client.get(self.video.get_absolute_url())
        self.assertContains(response, "<video")
        self.assertNotContains(response, "data-sfw-toggle")
        self.assertEqual(self.client.post(reverse("set_sfw"), {"enabled": "0"}).status_code, 403)

    @override_settings(ADS_ENABLED=False)
    def test_ads_master_off_wins_after_sfw_is_disabled(self):
        self.client.cookies[COOKIE_NAME] = "0"
        for url in (reverse("home"), self.video.get_absolute_url()):
            response = self.client.get(url)
            for value in ("data-ad-url", "js/popunder.js", "data-preroll-frame", "data-pause-ad-frame", "ads.example"):
                self.assertNotContains(response, value)
        for name in ("preroll_ad", "pause_ad"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 404)

    def test_studio_and_native_admin_preserve_protection_and_hide_original_links(self):
        self.client.force_login(self.staff)
        for url in (reverse("studio_dashboard"), reverse("video_manager"), reverse("video_manager_add"), reverse("video_manager_edit", args=[self.video.pk]), reverse("video_manager_delete", args=[self.video.pk]), reverse("admin:app_videos_change", args=[self.video.pk])):
            page = self.client.get(url)
            self.assertContains(page, "sfw-on")
            self.assertContains(page, "data-sfw-toggle")
            self.assertNotContains(page, 'href="/media/qa/video.mp4"')
            self.assertNotContains(page, 'href="/media/qa/thumb.webp"')
        self.client.cookies[COOKIE_NAME] = "0"
        self.assertContains(self.client.get(reverse("video_manager_edit", args=[self.video.pk])), 'href="/media/qa/video.mp4"')
