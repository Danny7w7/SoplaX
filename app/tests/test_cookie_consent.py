from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from ..consent import CONSENT_MAX_AGE, COOKIE_NAME, parse_preferences
from ..models import Videos
from .test_helpers import consent_value


class PreferenceParsingTests(SimpleTestCase):
    def test_missing_malformed_future_expired_and_old_versions_deny_analytics(self):
        now = 1_796_234_000
        invalid = (
            None, "", "accepted", "true", "v2.1.1", f"v1.{now}.1.1", f"v2.{now}.true",
            f"v2.{now + 1}.1", f"v2.{now - CONSENT_MAX_AGE}.1", f"v2.{now}.1\n",
            f"v2.{now}.1.1",
        )
        for value in invalid:
            with self.subTest(value=value):
                result = parse_preferences(value, now=now)
                self.assertFalse(result.decided)
                self.assertFalse(result.analytics)

    def test_accepting_and_declining_analytics_are_valid_choices(self):
        for analytics in (False, True):
            value = consent_value(analytics=analytics, saved_at=1_796_234_000)
            result = parse_preferences(value, now=1_796_234_001)
            self.assertTrue(result.decided)
            self.assertEqual(result.analytics, analytics)


@override_settings(
    SFW_ENABLED=False, ADS_ENABLED=True,
    GOOGLE_TAG_MANAGER_ENABLED=True, ACCESS_GATE_ENABLED=True, DEVTOOLS_GUARD_ENABLED=False,
    PLAY_AD_PREVIEW=False, POPUNDER_ENABLED=True, POPUNDER_PREVIEW=False,
    PREROLL_VAST_URL="https://vast.example/preroll", PAUSE_AD_VAST_URL="https://vast.example/pause",
    HOME_ADS={"HOME_TOP_BANNER": {"desktop": {"enabled": True, "format": "728x90", "url": "https://ads.example/banner"}}},
    PLAY_ADS={"PLAY_TOP_BANNER": {"desktop": {"enabled": True, "format": "728x90", "url": "https://ads.example/banner"}}},
)
class CookieConsentPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.video = Videos.objects.create(nombre="Video de prueba", video="qa/clip.mp4", visitas=0)

    def choose(self, analytics):
        self.client.cookies[COOKIE_NAME] = consent_value(analytics=analytics)

    def assert_no_analytics(self, response):
        self.assertEqual(response.status_code, 200)
        for text in ("google-tag-manager.js", "gtm.js?id="):
            self.assertNotContains(response, text)
        policy = response["Content-Security-Policy"]
        for origin in ("googletagmanager.com", "google-analytics.com"):
            self.assertNotIn(origin, policy)
        self.assertIn("script-src 'self' https://static.cloudflareinsights.com", policy.split("; "))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("Cookie", response["Vary"])

    def assert_ads_available(self):
        home = self.client.get(reverse("home"))
        video = self.client.get(self.video.get_absolute_url())
        for response in (home, video):
            self.assertContains(response, 'data-ad-url="https://ads.example/banner"')
            self.assertContains(response, 'data-access-check="true"')
            self.assertIn("https://ads.example", response["Content-Security-Policy"])
        self.assertContains(home, "data-popunder-zone=")
        self.assertIn("https://s.pemsrv.com", home["Content-Security-Policy"])
        self.assertContains(video, f'data-preroll-frame="{reverse("preroll_ad")}"')
        self.assertContains(video, f'data-pause-ad-frame="{reverse("pause_ad")}"')
        return home, video

    def test_first_visit_and_necessary_only_choice_keep_ads_without_analytics(self):
        for choice in (None, False):
            if choice is not None:
                self.choose(choice)
            for response in self.assert_ads_available():
                self.assert_no_analytics(response)

    def test_invalid_expired_and_legacy_preferences_do_not_hide_ads_or_grant_analytics(self):
        for value in ("true", "v2.1000000000.1", consent_value().replace("v2.", "v1.") + ".0"):
            self.client.cookies[COOKIE_NAME] = value
            for response in self.assert_ads_available():
                self.assert_no_analytics(response)

    def test_analytics_consent_adds_google_while_ads_remain_available(self):
        self.choose(True)
        for response in self.assert_ads_available():
            self.assertContains(response, "js/google-tag-manager.js")
            self.assertIn("https://www.googletagmanager.com", response["Content-Security-Policy"])

    def test_direct_ad_documents_work_before_and_after_each_analytics_choice(self):
        for choice in (None, False, True):
            if choice is not None:
                self.choose(choice)
            for route in ("preroll_ad", "pause_ad"):
                self.assertEqual(self.client.get(reverse(route)).status_code, 200)

    def test_revoking_analytics_keeps_banners_popunder_and_video_ads_available(self):
        self.choose(True)
        self.assertContains(self.client.get(reverse("home")), "js/google-tag-manager.js")
        self.choose(False)
        for response in self.assert_ads_available():
            self.assert_no_analytics(response)
        self.assertEqual(self.client.get(reverse("preroll_ad")).status_code, 200)

    def test_notice_preferences_and_policy_are_available_without_optional_tags(self):
        home = self.client.get(reverse("home"))
        for value in ('data-cookie-reject', 'data-cookie-accept', 'data-cookie-settings', 'name="analytics"', 'Accept essential only'):
            self.assertContains(home, value)
        self.assertNotContains(home, 'name="advertising"')
        self.assertContains(home, "Ads appear regardless of your choice")
        policy = self.client.get(reverse("privacy"))
        self.assertContains(policy, "contact@soplax.com")
        self.assertNotContains(policy, 'id="age-gate"')
        self.assert_no_analytics(policy)
        self.assertNotContains(self.client.get(reverse("admin:login")), "data-cookie-consent")
