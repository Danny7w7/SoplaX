from django.test import TestCase, override_settings
from django.urls import reverse

from ..models import Usuario, Videos


@override_settings(SFW_ENABLED=False, ADS_ENABLED=True, ACCESS_GATE_ENABLED=False, DEVTOOLS_GUARD_ENABLED=False, POPUNDER_ENABLED=True, POPUNDER_PREVIEW=False, PLAY_AD_PREVIEW=False, HOME_ADS={}, PLAY_ADS={})
class PopunderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.video = Videos.objects.create(nombre="Video para popunder", video="qa/clip.mp4", miniatura="qa/thumb.webp", visitas=0)

    def test_home_marks_featured_actions_and_thumbnails_and_keeps_executable_scripts_local(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, 'data-popunder-zone="6116456"')
        self.assertContains(response, 'data-popunder-period="30"')
        self.assertContains(response, 'data-popunder-trigger', count=3)
        self.assertContains(response, 'data-popunder-notice', count=1)
        self.assertNotContains(response, 'catalog__ad-note')
        self.assertContains(response, "js/popunder.js")
        self.assertContains(response, "Advertisement: playing the video")
        self.assertNotContains(response, "popMagic")
        directives = response["Content-Security-Policy"].split("; ")
        self.assertIn("script-src 'self' https://static.cloudflareinsights.com", directives)
        self.assertIn("connect-src 'self' https://cloudflareinsights.com https://s.pemsrv.com", directives)
        self.assertEqual(response["Referrer-Policy"], "strict-origin-when-cross-origin")

    def test_search_playback_accounts_and_empty_catalog_have_no_popunder(self):
        responses = [self.client.get(reverse("home"), {"search": "Video"}), self.client.get(self.video.get_absolute_url()), self.client.get(reverse("login"))]
        for response in responses:
            self.assertNotContains(response, "data-popunder-zone")
            self.assertNotContains(response, "js/popunder.js")
            self.assertNotIn("s.pemsrv.com", response["Content-Security-Policy"])
        Videos.objects.all().delete()
        self.assertNotContains(self.client.get(reverse("home")), "data-popunder-zone")

    def test_disabled_preview_and_authenticated_users_do_not_load_popunders(self):
        for settings in ({"POPUNDER_ENABLED": False}, {"POPUNDER_PREVIEW": True}):
            with override_settings(**settings):
                self.assertNotContains(self.client.get(reverse("home")), "js/popunder.js")
        for username, is_staff in (("popunder-member", False), ("popunder-staff", True)):
            with self.subTest(is_staff=is_staff):
                user = Usuario.objects.create_user(
                    username=username, email=f"{username}@example.com", is_staff=is_staff,
                )
                self.client.force_login(user)
                response = self.client.get(reverse("home"))
                self.assertNotContains(response, "js/popunder.js")
                self.assertNotIn("s.pemsrv.com", response["Content-Security-Policy"])
                self.client.logout()

    @override_settings(PLAY_AD_PREVIEW=True, POPUNDER_PREVIEW=False)
    def test_popunder_can_run_locally_without_changing_the_play_preview(self):
        self.assertContains(self.client.get(reverse("home")), "js/popunder.js")

    @override_settings(ACCESS_GATE_ENABLED=True)
    def test_first_visit_with_access_check_preserves_popunder_configuration(self):
        response = self.client.get(reverse("home"))
        self.assertTemplateUsed(response, "index.html")
        self.assertContains(response, 'data-access-state="pending"')
        self.assertContains(response, "js/popunder.js")
        self.assertIn("s.pemsrv.com", response["Content-Security-Policy"])
