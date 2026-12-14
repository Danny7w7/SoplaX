"""Frases que se intercalan en el título de la pestaña cuando la visita se va a otra."""
from django.test import TestCase, override_settings
from django.urls import reverse

from ..models import Usuario


ATTRIBUTE = b"data-away-titles="


@override_settings(
    SFW_ENABLED=False,
    ADS_ENABLED=False,
    ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False,
    GOOGLE_TAG_MANAGER_ENABLED=False,
    HOME_ADS={},
    POPUNDER_ENABLED=False,
)
class AwayTitlesTests(TestCase):
    def test_public_pages_carry_the_phrases_in_each_language(self):
        english = self.client.get("/en/")
        self.assertContains(english, "Leaving already? 😏|Leaving me wanting more? 😈")
        self.assertContains(english, "The best part is coming 💋")
        spanish = self.client.get("/es/")
        self.assertContains(spanish, "¿Ya te vas? 😏|¿Me vas a dejar con ganas? 😈")
        self.assertContains(spanish, "Lo mejor viene ahora 💋")

    def test_studio_leaves_the_tab_title_alone(self):
        user = Usuario.objects.create_user(username="away-staff", is_staff=True, is_superuser=True)
        self.client.force_login(user)
        response = self.client.get(reverse("studio_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(ATTRIBUTE, response.content)
