from django.test import TestCase, override_settings
from django.urls import reverse

from ..models import Usuario, Videos


@override_settings(SFW_ENABLED=False, ADS_ENABLED=True, HOME_ADS={}, PLAY_ADS={}, VIDEO_SLIDER_ZONE_ID=6131258, PLAY_AD_PREVIEW=False)
class VideoSliderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Videos.objects.bulk_create([
            Videos(nombre=f"Video slider {index}", video="upload/videos/example.mp4", visitas=0)
            for index in range(3)
        ])

    def policy(self, response):
        return response["Content-Security-Policy"].split("; ")

    def test_listings_configure_the_slider_and_allow_only_the_local_frame(self):
        frame_url = reverse("video_slider_ad")
        for route in ("home", "popular_videos", "latest_videos"):
            with self.subTest(route=route):
                response = self.client.get(reverse(route))
                self.assertContains(response, f'data-video-slider-frame="{frame_url}"', count=1)
                self.assertContains(response, 'data-video-slider-period="30"')
                self.assertContains(response, "js/video-slider.js")
                self.assertContains(response, "css/components/video-slider.css")
                self.assertNotContains(response, "ad-provider.js")
                # Only the local frame; ExoClick's origins stay out of the page.
                self.assertIn("frame-src 'self'", self.policy(response))

    def test_search_play_and_other_hubs_do_not_get_the_slider(self):
        video = Videos.objects.first()
        responses = (
            self.client.get(reverse("home"), {"search": "slider"}),
            self.client.get(video.get_absolute_url()),
            self.client.get(reverse("categories_index")),
        )
        for response in responses:
            with self.subTest(path=response.request["PATH_INFO"]):
                self.assertNotContains(response, "data-video-slider")

    def test_frame_document_loads_the_zone_with_its_own_policy(self):
        response = self.client.get(reverse("video_slider_ad"))
        self.assertContains(response, '<ins class="eas6a97888e31" data-zoneid="6131258"></ins>', html=True)
        self.assertContains(response, 'src="https://a.magsrv.com/ad-provider.js"')
        self.assertContains(response, "js/video-slider-creative.js")
        self.assertEqual(response["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow, nosnippet")
        policy = self.policy(response)
        self.assertIn("frame-ancestors 'self'", policy)
        self.assertIn("script-src 'self' https: 'unsafe-inline' 'unsafe-eval'", policy)
        self.assertIn("form-action 'none'", policy)

    def test_disabled_slider_has_no_frame_or_settings(self):
        for overrides in ({"VIDEO_SLIDER_ZONE_ID": 0}, {"ADS_ENABLED": False}):
            with self.subTest(overrides=overrides), self.settings(**overrides):
                self.assertEqual(self.client.get(reverse("video_slider_ad")).status_code, 404)
                response = self.client.get(reverse("home"))
                self.assertNotContains(response, "data-video-slider")
                self.assertNotIn("frame-src 'self'", self.policy(response))

    @override_settings(SFW_ENABLED=True, DEVELOPMENT=True)
    def test_sfw_blocks_the_slider_and_its_frame(self):
        self.assertNotContains(self.client.get(reverse("home")), "data-video-slider")
        self.assertEqual(self.client.get(reverse("video_slider_ad")).status_code, 404)

    def test_authenticated_members_do_not_receive_video_slider(self):
        member = Usuario.objects.create_user(username="slider-member", email="slider-member@example.com")
        self.client.force_login(member)
        for route in ("home", "popular_videos", "latest_videos"):
            with self.subTest(route=route):
                response = self.client.get(reverse(route))
                self.assertNotContains(response, "data-video-slider")
                self.assertNotIn("frame-src 'self'", self.policy(response))
        self.assertEqual(self.client.get(reverse("video_slider_ad")).status_code, 404)
