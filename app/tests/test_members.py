from unittest.mock import patch
from urllib.parse import urlsplit

from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from ..models import (
    Actor, Categoria, EstadoRevision, Estudio, FavoritoVideo, HistorialVideo, ReaccionVideo,
    RegistroPendiente, SeguimientoActor, SeguimientoEstudio, Usuario, Videos,
)


PASSWORD = "a-strong-passphrase-99"
VAST_PREROLL = "https://s.magsrv.com/v1/vast.php?idz=6116126"
VAST_PAUSE = "https://s.magsrv.com/v1/vast.php?idz=6116484"
BANNER_ADS = {
    "PLAY_TOP_BANNER": {
        "desktop": {"enabled": True, "format": "728x90", "url": "https://a.magsrv.com/iframe.php?idzone=1&size=728x90"},
    },
}
HOME_BANNERS = {
    "HOME_TOP_BANNER": {
        "desktop": {"enabled": True, "format": "728x90", "url": "https://a.magsrv.com/iframe.php?idzone=2&size=728x90"},
    },
}


@override_settings(
    SFW_ENABLED=False,
    ADS_ENABLED=True,
    ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False,
    POPUNDER_ENABLED=True,
    POPUNDER_PREVIEW=False,
    PLAY_AD_PREVIEW=False,
    VIDEO_SLIDER_ZONE_ID=6131258,
    PREROLL_VAST_URL=VAST_PREROLL,
    PAUSE_AD_VAST_URL=VAST_PAUSE,
    HOME_ADS=HOME_BANNERS,
    PLAY_ADS=BANNER_ADS,
)
class MemberAdReductionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.video = Videos.objects.create(
            nombre="Escena de prueba",
            video="upload/videos/clip.mp4",
            miniatura="upload/Miniaturas/Premium/clip.webp",
            visitas=10,
        )
        cls.member = Usuario.objects.create_user(
            username="member1", email="member@example.net", password=PASSWORD, is_staff=False,
        )

    def test_guest_sees_intrusive_and_passive_ads(self):
        home = self.client.get(reverse("home"))
        self.assertContains(home, "js/popunder.js")
        self.assertContains(home, "data-video-slider-frame")
        self.assertContains(home, "https://a.magsrv.com/iframe.php?idzone=2")
        self.assertContains(home, "Create a free account to browse without popunders.")

        play = self.client.get(self.video.get_absolute_url())
        self.assertContains(play, "data-preroll-frame")
        self.assertContains(play, "data-pause-ad-frame")
        self.assertContains(play, "https://a.magsrv.com/iframe.php?idzone=1")
        self.assertEqual(self.client.get(reverse("pause_ad")).status_code, 200)
        self.assertEqual(self.client.get(reverse("video_slider_ad")).status_code, 200)

    def test_authenticated_member_skips_popunder_slider_and_pause_ad_but_keeps_preroll_and_banners(self):
        self.client.force_login(self.member)

        home = self.client.get(reverse("home"))
        self.assertNotContains(home, "js/popunder.js")
        self.assertNotContains(home, "data-popunder-zone")
        self.assertNotContains(home, "data-video-slider-frame")
        self.assertNotContains(home, "js/video-slider.js")
        self.assertContains(home, "https://a.magsrv.com/iframe.php?idzone=2")

        for hub_route in ("popular_videos", "latest_videos"):
            with self.subTest(hub_route=hub_route):
                response = self.client.get(reverse(hub_route))
                self.assertNotContains(response, "data-video-slider-frame")

        play = self.client.get(self.video.get_absolute_url())
        self.assertNotContains(play, "data-pause-ad-frame")
        self.assertNotContains(play, "js/pause-ad.js")
        self.assertContains(play, "data-preroll-frame")
        self.assertContains(play, "https://a.magsrv.com/iframe.php?idzone=1")

        self.assertEqual(self.client.get(reverse("pause_ad")).status_code, 404)
        self.assertEqual(self.client.get(reverse("video_slider_ad")).status_code, 404)
        self.assertEqual(self.client.get(reverse("preroll_ad")).status_code, 200)


@override_settings(
    DEVELOPMENT=True,
    SFW_ENABLED=False,
    ADS_ENABLED=False,
    ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class SimplifiedRegistrationAndNextFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        mail.outbox.clear()

    def email_link(self):
        return next(line for line in mail.outbox[-1].body.splitlines() if line.startswith("http"))

    def test_registration_allows_blank_alias_and_preserves_internal_next_url(self):
        video = Videos.objects.create(nombre="Clip destino", video="upload/videos/dest.mp4", visitas=0)
        target_path = video.get_absolute_url()

        page = self.client.get(reverse("register"), {"next": target_path})
        self.assertContains(page, "What you get with a free account")
        self.assertContains(page, f'name="next" value="{target_path}"')

        response = self.client.post(reverse("register"), {"email": "Discreto@example.net", "next": target_path})
        self.assertRedirects(response, reverse("account_email_sent"))
        pending = RegistroPendiente.objects.get()
        self.assertEqual(pending.next_url, target_path)

        link_path = urlsplit(self.email_link()).path
        self.assertRedirects(self.client.get(link_path), reverse("register_confirm"))
        confirm_page = self.client.get(reverse("register_confirm"))
        self.assertContains(confirm_page, "Display name (optional)")
        self.assertNotContains(confirm_page, "Last name")

        done = self.client.post(
            reverse("register_confirm"),
            {"first_name": "", "password1": PASSWORD, "password2": PASSWORD},
        )
        self.assertRedirects(done, target_path)
        user = Usuario.objects.get(email="discreto@example.net")
        self.assertEqual(user.first_name, "")
        self.assertEqual(user.last_name, "")
        self.assertEqual(user.nombre_visible, "discreto")

        home = self.client.get(reverse("home"))
        self.assertContains(home, "discreto")
        self.assertNotContains(home, user.username)

    def test_registration_rejects_external_next_url(self):
        self.client.post(reverse("register"), {"email": "safe@example.net", "next": "https://evil.example/steal"})
        pending = RegistroPendiente.objects.get()
        self.assertEqual(pending.next_url, "")
        self.client.get(urlsplit(self.email_link()).path)
        done = self.client.post(
            reverse("register_confirm"),
            {"first_name": "Nyx", "password1": PASSWORD, "password2": PASSWORD},
        )
        self.assertRedirects(done, reverse("home"))
        user = Usuario.objects.get(email="safe@example.net")
        self.assertEqual(user.nombre_visible, "Nyx")


@override_settings(
    DEVELOPMENT=True,
    SFW_ENABLED=False,
    ADS_ENABLED=False,
    ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class MemberInteractionsAndLibraryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.cat_fav = Categoria.objects.create(nombre="Favorita")
        cls.cat_other = Categoria.objects.create(nombre="Otra")
        cls.cat_bad = Categoria.objects.create(nombre="Descartada")

        cls.network = Estudio.objects.create(nombre="Red Principal", estado=EstadoRevision.APROBADO)
        cls.sub_studio = Estudio.objects.create(nombre="Sitio Hijo", red=cls.network, estado=EstadoRevision.APROBADO)
        cls.pending_studio = Estudio.objects.create(nombre="Estudio Pendiente", estado=EstadoRevision.PENDIENTE)

        cls.actor_ok = Actor.objects.create(nombre="Valeria", estado=EstadoRevision.APROBADO)
        cls.actor_pending = Actor.objects.create(nombre="Oculta", estado=EstadoRevision.PENDIENTE)

        cls.video_a = Videos.objects.create(
            nombre="Video A", video="upload/videos/a.mp4", duracion_segundos=600, visitas=10, estudio=cls.sub_studio,
        )
        cls.video_a.categorias.add(cls.cat_fav)
        cls.video_a.actores.add(cls.actor_ok)

        cls.video_b = Videos.objects.create(
            nombre="Video B", video="upload/videos/b.mp4", duracion_segundos=300, visitas=500,
        )
        cls.video_b.categorias.add(cls.cat_other)

        cls.video_c = Videos.objects.create(
            nombre="Video C", video="upload/videos/c.mp4", duracion_segundos=400, visitas=50,
        )
        cls.video_c.categorias.add(cls.cat_bad)

        cls.video_match = Videos.objects.create(
            nombre="Video Recomendado", video="upload/videos/rec.mp4", duracion_segundos=500, visitas=5, estudio=cls.sub_studio,
        )
        cls.video_match.categorias.add(cls.cat_fav)
        cls.video_match.actores.add(cls.actor_ok)

        cls.video_no_file = Videos.objects.create(nombre="Sin archivo", video="", visitas=0)

        cls.user = Usuario.objects.create_user(
            username="u1", first_name="Luna", email="luna@example.net", password=PASSWORD,
        )
        cls.other_user = Usuario.objects.create_user(
            username="u2", first_name="Sol", email="sol@example.net", password=PASSWORD,
        )

    def setUp(self):
        cache.clear()
        self.client.force_login(self.user)

    def ajax_post(self, url, data=None):
        return self.client.post(
            url,
            data or {},
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

    def test_guest_actions_return_401_for_json_and_modal_triggers_in_html(self):
        guest = Client()
        play = guest.get(self.video_a.get_absolute_url())
        self.assertContains(play, 'id="member-modal"')
        self.assertContains(play, "data-member-prompt")

        response = guest.post(
            reverse("video_save_toggle", args=[self.video_a.pk]),
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 401)
        self.assertIn("login_url", response.json())

    def test_reaction_toggle_switch_and_approval_percent(self):
        url = reverse("video_reaction", args=[self.video_a.pk])

        r1 = self.ajax_post(url, {"valor": "1"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json(), {"reaction": 1, "likes": 1, "dislikes": 0, "total_votes": 1, "approval_percent": 100})

        # Second user dislikes -> 50% approval
        ReaccionVideo.objects.create(usuario=self.other_user, video=self.video_a, valor=ReaccionVideo.Valor.NO_ME_GUSTA)
        r2 = self.ajax_post(url, {"valor": "-1"})
        self.assertEqual(r2.json(), {"reaction": -1, "likes": 0, "dislikes": 2, "total_votes": 2, "approval_percent": 0})

        # Clicking dislike again clears reaction
        r3 = self.ajax_post(url, {"valor": "-1"})
        self.assertEqual(r3.json(), {"reaction": 0, "likes": 0, "dislikes": 1, "total_votes": 1, "approval_percent": 0})

        # Rejects invalid value and non-playable video
        self.assertEqual(self.ajax_post(url, {"valor": "5"}).status_code, 400)
        self.assertEqual(self.ajax_post(reverse("video_reaction", args=[self.video_no_file.pk]), {"valor": "1"}).status_code, 404)

    def test_save_toggle_and_saved_library_view(self):
        url = reverse("video_save_toggle", args=[self.video_a.pk])
        on = self.ajax_post(url)
        self.assertEqual(on.status_code, 200)
        self.assertEqual(on.json()["saved"], True)

        saved_page = self.client.get(reverse("member_saved"))
        self.assertEqual(saved_page.status_code, 200)
        self.assertEqual(saved_page["X-Robots-Tag"], "noindex, nofollow")
        self.assertContains(saved_page, self.video_a.nombre)

        off = self.ajax_post(url)
        self.assertEqual(off.json()["saved"], False)
        self.assertFalse(FavoritoVideo.objects.filter(usuario=self.user, video=self.video_a).exists())

    def test_progress_continue_watching_pause_delete_and_clear(self):
        progress_url = reverse("video_progress", args=[self.video_a.pk])
        # Save mid-video progress -> resumable
        resp = self.client.post(progress_url, {"posicion_segundos": "125", "duracion_segundos": "600"})
        self.assertEqual(resp.status_code, 204)
        entry = HistorialVideo.objects.get(usuario=self.user, video=self.video_a)
        self.assertEqual(entry.posicion_segundos, 125)
        self.assertFalse(entry.completado)
        self.assertEqual(entry.progreso_porcentaje, 21)

        play = self.client.get(self.video_a.get_absolute_url())
        self.assertContains(play, 'data-resume-seconds="125"')
        self.assertContains(play, "Resumed from 2:05")

        home = self.client.get(reverse("home"))
        self.assertContains(home, "Continue watching")
        self.assertContains(home, '<progress class="video-card__progress" value="21" max="100"')

        # Reaching >= 90% marks completed and removes resume prompt
        self.client.post(progress_url, {"posicion_segundos": "560", "duracion_segundos": "600"})
        entry.refresh_from_db()
        self.assertTrue(entry.completado)
        play_done = self.client.get(self.video_a.get_absolute_url())
        self.assertNotContains(play_done, "data-resume-seconds=")

        # Pausing history stops recording new videos
        pause_resp = self.ajax_post(reverse("member_history_pause"))
        self.assertEqual(pause_resp.json(), {"paused": True})
        self.client.post(reverse("video_progress", args=[self.video_b.pk]), {"posicion_segundos": "80", "duracion_segundos": "300"})
        self.assertFalse(HistorialVideo.objects.filter(usuario=self.user, video=self.video_b).exists())

        # Delete single entry and clear all
        self.ajax_post(reverse("member_history_pause"))  # resume
        self.client.post(reverse("video_progress", args=[self.video_b.pk]), {"posicion_segundos": "80", "duracion_segundos": "300"})
        del_one = self.ajax_post(reverse("member_history_delete_item", args=[self.video_a.pk]))
        self.assertEqual(del_one.json(), {"removed": True})
        self.assertFalse(HistorialVideo.objects.filter(usuario=self.user, video=self.video_a).exists())
        self.assertTrue(HistorialVideo.objects.filter(usuario=self.user, video=self.video_b).exists())

        cleared = self.ajax_post(reverse("member_history_clear"))
        self.assertEqual(cleared.json(), {"cleared": 1})
        self.assertFalse(HistorialVideo.objects.filter(usuario=self.user).exists())

    def test_follow_actor_and_studio_network_populates_following_feed(self):
        # Rejects pending profiles
        self.assertEqual(self.ajax_post(reverse("actor_follow_toggle", args=[self.actor_pending.pk])).status_code, 404)
        self.assertEqual(self.ajax_post(reverse("studio_follow_toggle", args=[self.pending_studio.pk])).status_code, 404)

        r_actor = self.ajax_post(reverse("actor_follow_toggle", args=[self.actor_ok.pk]))
        self.assertEqual(r_actor.json(), {"following": True, "followers_count": 1})

        # Following the parent network includes videos from its approved sub-studio
        r_studio = self.ajax_post(reverse("studio_follow_toggle", args=[self.network.pk]))
        self.assertEqual(r_studio.json(), {"following": True, "followers_count": 1})

        feed = self.client.get(reverse("member_following"))
        self.assertEqual(feed.status_code, 200)
        self.assertContains(feed, self.actor_ok.nombre)
        self.assertContains(feed, self.network.nombre)
        self.assertContains(feed, self.video_a.nombre)
        self.assertContains(feed, self.video_match.nombre)
        self.assertNotContains(feed, self.video_b.nombre)

    def test_for_you_and_play_recommendations_personalize_and_exclude_dislikes(self):
        SeguimientoActor.objects.create(usuario=self.user, actor=self.actor_ok)
        ReaccionVideo.objects.create(usuario=self.user, video=self.video_a, valor=ReaccionVideo.Valor.ME_GUSTA)
        ReaccionVideo.objects.create(usuario=self.user, video=self.video_c, valor=ReaccionVideo.Valor.NO_ME_GUSTA)

        for_you = self.client.get(reverse("member_for_you"))
        self.assertEqual(for_you.status_code, 200)
        listed = list(for_you.context["videos"])
        self.assertNotIn(self.video_c, listed)
        self.assertEqual(listed[0], self.video_match)

        # Play recommendations also exclude disliked video and prioritize followed/liked affinity
        play = self.client.get(self.video_b.get_absolute_url())
        recommended = list(play.context["recommended_videos"])
        self.assertNotIn(self.video_c, recommended)
        self.assertIn(self.video_match, recommended[:2])

    def test_member_pages_respect_design_rules_privacy_and_bilingual_routes(self):
        routes = [
            "member_library",
            "member_saved",
            "member_likes",
            "member_history",
            "member_following",
            "member_for_you",
        ]
        guest = Client()
        for route in routes:
            with self.subTest(guest_route=route):
                redirected = guest.get(reverse(route))
                self.assertEqual(redirected.status_code, 302)
                self.assertIn(reverse("login"), redirected["Location"])

        for route in routes:
            with self.subTest(member_route=route):
                response = self.client.get(reverse(route))
                html = response.content.decode()
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")
                self.assertIn("no-store", response["Cache-Control"])
                self.assertNotIn('style="', html)
                self.assertContains(response, "css/site.min.css")

        es_library = self.client.get("/es/mi-biblioteca/")
        self.assertEqual(es_library.status_code, 200)
        self.assertContains(es_library, "Mi biblioteca")
        self.assertContains(es_library, 'href="/en/my-library/"')

        es_for_you = self.client.get("/es/para-ti/")
        self.assertEqual(es_for_you.status_code, 200)
        self.assertContains(es_for_you, "Para ti")

    def test_profile_alias_update_and_csrf_enforcement(self):
        resp = self.client.post(reverse("member_profile_update"), {"first_name": "  Estrella  "})
        self.assertRedirects(resp, reverse("member_library"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.nombre_visible, "Estrella")

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post(reverse("video_save_toggle", args=[self.video_a.pk])).status_code, 403)
