from unittest.mock import patch
from urllib.parse import urlsplit

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.translation import override

from ..account_mail import send_registration_email
from ..models import Actor, EstadoRevision, SEOSettings, Videos
from ..seo.metadata import resolve
from ..seo.reports import page_context


@override_settings(PUBLIC_BASE_URL="https://soplax.example", ADS_ENABLED=False, ACCESS_GATE_ENABLED=False,
                   DEVTOOLS_GUARD_ENABLED=False, GOOGLE_TAG_MANAGER_ENABLED=False)
class PublicLanguageTests(TestCase):
    def test_home_prefers_english_and_preserves_the_query_on_old_links(self):
        self.client.cookies["django_language"] = "es"
        response = self.client.get("/?utm_source=campaign&page=2", HTTP_ACCEPT_LANGUAGE="es-CO")
        self.assertRedirects(response, "/en/?utm_source=campaign&page=2", status_code=301, fetch_redirect_response=False)
        for lang in ("en", "es"):
            with self.subTest(lang=lang):
                self.assertRedirects(self.client.get(f"/{lang}"), f"/{lang}/", status_code=301)

    def test_catalog_language_switch_keeps_query_and_never_indexes_search(self):
        response = self.client.get("/es/?search=viaje+%26+mar&page=1", HTTP_ACCEPT_LANGUAGE="en-US")
        self.assertEqual(response["Content-Language"], "es")
        self.assertContains(response, '<html lang="es"')
        self.assertContains(response, "Resultados para")
        self.assertContains(response, 'href="/en/?search=viaje+%26+mar&amp;page=1"')
        self.assertContains(response, 'name="robots" content="noindex, follow"')
        self.assertNotContains(response, '<link rel="alternate"')

    def test_catalog_counts_and_footer_credit_in_both_languages(self):
        Videos.objects.bulk_create([
            Videos(nombre="Paisaje", video="sample.mp4", visitas=0),
            Videos(nombre="Mar", video="sample.mp4", visitas=0),
        ])
        for lang, plural, singular, views in (
            ("en", "2 videos available", "1 video available", "0 views"),
            ("es", "2 videos", "1 video", "0 reproducciones"),
        ):
            with self.subTest(lang=lang):
                home = self.client.get(f"/{lang}/")
                self.assertContains(home, f'<p class="catalog__count">{plural}</p>', html=True)
                self.assertContains(home, f'<p class="video-card__meta">{views}</p>', html=True, count=2)
                if lang == "es":
                    self.assertContains(home, 'class="site-footer__credit" lang="es"')
                    self.assertContains(home, "Hecho por un aprendiz del SENA")
                else:
                    self.assertNotContains(home, "Hecho por un aprendiz del SENA")
                search = self.client.get(f"/{lang}/", {"search": "Paisaje"})
                self.assertContains(search, f'<p class="catalog__count">{singular}</p>', html=True)

    def test_indexable_pages_link_to_the_same_content_in_both_languages(self):
        video = Videos.objects.create(nombre="Clip", video="sample.mp4", visitas=0)
        actor = Actor.objects.create(nombre="Perfil", estado=EstadoRevision.APROBADO)
        video.actores.add(actor)
        paths = [
            ("/en/", "/es/"),
            ("/en/privacy/", "/es/privacidad/"),
            (f"/en/watch/clip-{video.pk}/", f"/es/watch/clip-{video.pk}/"),
            (f"/en/actors/perfil-{actor.pk}/", f"/es/actores/perfil-{actor.pk}/"),
        ]
        for en, es in paths:
            for current, alternate in ((en, es), (es, en)):
                with self.subTest(path=current):
                    response = self.client.get(current)
                    self.assertContains(response, f'<link rel="canonical" href="https://soplax.example{current}">', count=1)
                    self.assertContains(response, f'hreflang="en" href="https://soplax.example{en}"')
                    self.assertContains(response, f'hreflang="es" href="https://soplax.example{es}"')
                    self.assertContains(response, f'hreflang="x-default" href="https://soplax.example{en}"')
                    self.assertContains(response, f'class="button button--ghost button--sm language-switcher" href="{alternate}"')

    def test_video_shows_spanish_title_and_description_under_es_with_the_same_slug(self):
        video = Videos.objects.create(
            nombre="Angela White Night Shift Nurse", descripcion="Angela White covers the night shift.",
            nombre_es="Angela White enfermera del turno de noche", descripcion_es="Angela White cubre el turno de noche.",
            video="sample.mp4", visitas=0,
        )
        en = f"/en/watch/angela-white-night-shift-nurse-{video.pk}/"
        es = f"/es/watch/angela-white-night-shift-nurse-{video.pk}/"
        english = self.client.get(en)
        self.assertContains(english, ">Angela White Night Shift Nurse</h1>")
        self.assertContains(english, "Angela White covers the night shift.")
        self.assertNotContains(english, "enfermera")
        spanish = self.client.get(es)
        self.assertEqual(spanish.status_code, 200)
        self.assertContains(spanish, ">Angela White enfermera del turno de noche</h1>")
        self.assertContains(spanish, '<meta name="description" content="Angela White cubre el turno de noche."')
        self.assertContains(spanish, '"name":"Angela White enfermera del turno de noche"', count=2)
        self.assertContains(spanish, 'aria-current="page">Angela White enfermera del turno de noche</span>')
        self.assertNotContains(spanish, "Night Shift Nurse</h1>")
        self.assertContains(spanish, f'hreflang="en" href="https://soplax.example{en}"')

    def test_english_uses_english_defaults_when_saved_seo_copy_is_spanish(self):
        SEOSettings.objects.create(language_code="es", description="Descripción guardada en Studio.")
        english = self.client.get("/en/")
        self.assertContains(
            english,
            'name="description" content="Watch premium porn videos completely free in HD on SoplaX. Stream full-length XXX scenes, verified pornstars, and top studios updated daily with no signup."',
        )
        self.assertNotContains(english, "Descripción guardada en Studio.")
        self.assertContains(self.client.get("/es/"), 'name="description" content="Descripción guardada en Studio."')
        self.assertEqual(resolve(page_context("privacy")).public_url, "https://soplax.example/es/privacidad/")


@override_settings(PUBLIC_BASE_URL="https://soplax.example", DEVELOPMENT=True,
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class LocalizedAccountLinkTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_registration_email_and_form_use_the_requested_language(self):
        response = self.client.post("/es/register/", {"email": "spanish@example.test"})
        self.assertRedirects(response, "/es/accounts/email_sent/")
        email = mail.outbox[-1]
        self.assertEqual(email.subject, "SoplaX — Confirma tu correo")
        link = next(line for line in email.body.splitlines() if line.startswith("https://"))
        target = self.client.get(urlsplit(link).path, follow=True)
        self.assertEqual(target.request["PATH_INFO"], "/es/register/confirm/")
        self.assertContains(target, "Completar registro")

    def test_background_mail_can_restore_the_language_and_legacy_link_still_works(self):
        with override("en"):
            send_registration_email("worker@example.test", language="es")
        email = mail.outbox[-1]
        self.assertIn("Confirma tu correo", email.subject)
        link = next(line for line in email.body.splitlines() if line.startswith("https://"))
        old_path = urlsplit(link).path.removeprefix("/es")
        response = self.client.get(old_path, follow=True)
        self.assertContains(response, "Complete your registration")
        self.assertEqual(response.request["PATH_INFO"], "/en/register/confirm/")

    @patch("django_rq.get_queue")
    @override_settings(DEVELOPMENT=False)
    def test_mail_queue_receives_the_request_language(self, get_queue):
        self.client.post("/es/register/", {"email": "queue@example.test"})
        _, _, queued = get_queue.return_value.enqueue.mock_calls[0]
        self.assertEqual(queued["language"], "es")

    def test_old_account_post_redirects_without_discarding_form_data(self):
        response = self.client.post("/register/", {"email": "legacy@example.test"}, follow=True)
        self.assertEqual(response.redirect_chain, [
            (reverse("register"), 307), (reverse("account_email_sent"), 302),
        ])
        self.assertEqual(mail.outbox[-1].to, ["legacy@example.test"])
