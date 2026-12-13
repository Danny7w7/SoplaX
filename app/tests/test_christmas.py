"""Modo navideño temporal: se borra junto con app/christmas.py el 8 de enero de 2027."""
from datetime import date
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from ..christmas import christmas_active, christmas_countdown
from ..models import Usuario


STYLESHEET = b"css/seasonal/christmas.css"
GREETING = b"christmas-greeting"


class ChristmasWindowTests(SimpleTestCase):
    def test_turns_itself_off_on_january_8_2027(self):
        self.assertTrue(christmas_active(date(2026, 12, 12)))
        self.assertTrue(christmas_active(date(2027, 1, 7)))
        self.assertFalse(christmas_active(date(2027, 1, 8)))

    def test_countdown_follows_the_season(self):
        self.assertEqual(christmas_countdown(date(2026, 12, 13)), {"kind": "christmas", "days": 12})
        self.assertEqual(christmas_countdown(date(2026, 12, 23)), {"kind": "christmas", "days": 2})
        self.assertEqual(christmas_countdown(date(2026, 12, 24)), {"kind": "christmas_eve"})
        self.assertEqual(christmas_countdown(date(2026, 12, 25)), {"kind": "christmas_day"})
        self.assertEqual(christmas_countdown(date(2026, 12, 26)), {"kind": "new_year", "days": 6, "year": "2027"})
        self.assertEqual(christmas_countdown(date(2026, 12, 31)), {"kind": "new_year", "days": 1, "year": "2027"})
        self.assertEqual(christmas_countdown(date(2027, 1, 1)), {"kind": "happy_new_year", "year": "2027"})


@override_settings(
    SFW_ENABLED=False,
    ADS_ENABLED=False,
    ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False,
    GOOGLE_TAG_MANAGER_ENABLED=False,
    HOME_ADS={},
    POPUNDER_ENABLED=False,
)
class ChristmasPagesTests(TestCase):
    def test_public_pages_load_the_decorations_and_the_greeting(self):
        for url in (reverse("home"), reverse("login")):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn(STYLESHEET, response.content)
                self.assertIn(GREETING, response.content)

    def test_greeting_and_countdown_are_translated(self):
        with patch("app.christmas.timezone.localdate", return_value=date(2026, 12, 13)):
            response = self.client.get("/es/")
        self.assertContains(response, "SoplaX te desea felices fiestas")
        self.assertContains(response, "Faltan 12 días para Navidad")

    def test_countdown_announces_the_last_day_and_the_new_year(self):
        with patch("app.christmas.timezone.localdate", return_value=date(2026, 12, 31)):
            self.assertContains(self.client.get("/es/"), "Falta 1 día para 2027")
        with patch("app.christmas.timezone.localdate", return_value=date(2027, 1, 1)):
            self.assertContains(self.client.get("/en/"), "Happy 2027!")

    def test_studio_stays_undecorated(self):
        user = Usuario.objects.create_user(username="christmas-staff", is_staff=True, is_superuser=True)
        self.client.force_login(user)
        response = self.client.get(reverse("studio_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(STYLESHEET, response.content)

    def test_public_pages_return_to_normal_after_the_season(self):
        with patch("app.christmas.timezone.localdate", return_value=date(2027, 1, 8)):
            response = self.client.get(reverse("home"))
        self.assertNotIn(STYLESHEET, response.content)
        self.assertNotIn(GREETING, response.content)
