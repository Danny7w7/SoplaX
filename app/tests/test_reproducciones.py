from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core.management import CommandError, call_command
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from ..models import IntentoReproduccion, ReproduccionesDiarias, Videos
from ..reproducciones import TOKEN_AGE, registrar_intento, token_reproduccion


@override_settings(ACCESS_GATE_ENABLED=False)
class ReproduccionesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.video = Videos.objects.create(nombre="Video", video="sample.mp4", visitas=14)
        cls.url = reverse("registrar_reproduccion", args=[cls.video.pk])

    def test_opening_page_never_counts_and_retries_count_once(self):
        client = Client(enforce_csrf_checks=True)
        page = client.get(self.video.get_absolute_url())
        self.assertContains(page, "0 views")
        self.assertFalse(IntentoReproduccion.objects.exists())
        self.assertFalse(ReproduccionesDiarias.objects.exists())
        self.assertEqual(client.get(self.url).status_code, 405)
        data = {"intento": page.context["reproduccion_token"]}
        self.assertEqual(client.post(self.url, data).status_code, 403)
        data["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        for _ in range(2):
            self.assertEqual(client.post(self.url, data).status_code, 204)
        self.assertEqual(ReproduccionesDiarias.objects.get(video=self.video).total, 1)
        self.assertEqual(IntentoReproduccion.objects.count(), 1)
        self.video.refresh_from_db()
        self.assertEqual(self.video.visitas, 14)
        self.assertContains(client.get(self.video.get_absolute_url()), "1 view")

    def test_new_attempt_counts_again_and_invalid_attempts_do_not_count(self):
        def post(token):
            return self.client.post(self.url, {"intento": token})

        for _ in range(2):
            self.assertEqual(post(token_reproduccion(self.video.pk)).status_code, 204)
        self.assertEqual(post(token_reproduccion(self.video.pk + 1)).status_code, 400)
        self.assertEqual(post("invalid").status_code, 400)
        with patch("django.core.signing.time.time", return_value=timezone.now().timestamp() - TOKEN_AGE - 10):
            expired = token_reproduccion(self.video.pk)
        self.assertEqual(post(expired).status_code, 410)
        self.assertEqual(ReproduccionesDiarias.objects.get(video=self.video).total, 2)

    def test_throttled_request_does_not_record_a_play(self):
        with patch("app.reproducciones.is_ratelimited", return_value=True):
            response = self.client.post(self.url, {"intento": token_reproduccion(self.video.pk)})
        self.assertEqual(response.status_code, 429)
        self.assertFalse(IntentoReproduccion.objects.exists())

    def test_cleanup_only_removes_expired_receipts_and_can_be_repeated(self):
        now = timezone.now()
        active = IntentoReproduccion.objects.create(id=uuid4(), vence=now + timedelta(minutes=1))
        expired = IntentoReproduccion.objects.create(id=uuid4(), vence=now - timedelta(minutes=1))
        bucket = ReproduccionesDiarias.objects.create(video=self.video, dia=timezone.localdate(now), total=2)
        output = StringIO()
        call_command("limpiar_intentos_reproduccion", "--dry-run", stdout=output)
        self.assertIn("1 comprobantes vencidos", output.getvalue())
        self.assertTrue(IntentoReproduccion.objects.filter(pk=expired.pk).exists())
        for count in (1, 0):
            output = StringIO()
            call_command("limpiar_intentos_reproduccion", "--aplicar", stdout=output)
            self.assertIn(f"{count} comprobantes vencidos", output.getvalue())
        self.assertEqual(list(IntentoReproduccion.objects.values_list("pk", flat=True)), [active.pk])
        bucket.refresh_from_db()
        self.assertEqual(bucket.total, 2)

    @override_settings(DISPLAY_VIEWS_BOOST_ENABLED=True)
    def test_display_views_boost_is_variable_consistent_across_pages_and_preserves_real_studio_stats(self):
        from ..reproducciones import visitas_estimadas
        from ..templatetags.soplax import reproducciones as fmt_views

        other = Videos.objects.create(nombre="Segundo video", video="sample2.mp4", visitas=0)
        expected_one = visitas_estimadas(self.video.pk, 14)
        expected_two = visitas_estimadas(other.pk, 0)
        self.assertGreaterEqual(expected_two, 280)
        self.assertNotEqual(expected_one, expected_two)

        home = self.client.get(reverse("home"))
        play = self.client.get(self.video.get_absolute_url())
        self.assertContains(home, fmt_views(expected_one))
        self.assertContains(play, fmt_views(expected_one))

        # Cada apertura o reproducción real se amplifica sin alterar la BD real.
        ReproduccionesDiarias.objects.create(video=self.video, dia=timezone.localdate(), total=5)
        self.assertGreaterEqual(visitas_estimadas(self.video.pk, 19) - expected_one, 5 * 1_200)
        self.video.refresh_from_db()
        self.assertEqual(self.video.visitas, 14)

    @override_settings(DISPLAY_VIEWS_BOOST_ENABLED=True, SFW_ENABLED=False)
    def test_popular_shows_real_traffic_first_with_descending_public_counts(self):
        from ..reproducciones import con_reproducciones, ordenar_por_popularidad, visitas_publicas_video

        now = timezone.now()
        quiet = [
            Videos.objects.create(
                nombre=f"Sin tráfico {n}", video=f"q{n}.mp4", visitas=0,
                fecha_publicacion=None if n % 3 == 0 else now - timedelta(days=n % 10, hours=n % 5),
            )
            for n in range(60)
        ]
        busy = Videos.objects.create(nombre="Con tráfico", video="busy.mp4", visitas=50)
        ReproduccionesDiarias.objects.create(video=busy, dia=timezone.localdate(), total=30)
        ranked = list(ordenar_por_popularidad(con_reproducciones(Videos.objects.filter(pk__in=[v.pk for v in quiet + [busy]]))))
        counts = [visitas_publicas_video(video) for video in ranked]
        self.assertEqual(ranked[0], busy)
        self.assertGreaterEqual(counts[0], 80 * 1_200)
        self.assertEqual(counts, sorted(counts, reverse=True))
        self.assertEqual([video._visitas_publicas for video in ranked], counts)


    def test_display_views_never_go_below_floor_and_ramp_to_filler_in_a_week(self):
        from datetime import date, datetime, time
        from ..reproducciones import visitas_estimadas

        today = date(2026, 12, 20)
        for video_id in range(1, 400):
            full = visitas_estimadas(video_id, hoy=today)
            self.assertGreaterEqual(full, 1_000)
            daily = []
            for days in range(9):
                published = timezone.make_aware(datetime.combine(today - timedelta(days=days), time(12)))
                daily.append(visitas_estimadas(video_id, publicado=published, hoy=today))
            self.assertTrue(all(1_000 <= count <= full for count in daily))
            self.assertLessEqual(daily[0], min(full, 1_300))
            self.assertEqual(daily, sorted(daily))
            self.assertEqual(daily[7], full)
            self.assertEqual(daily[8], full)


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL for concurrent writes.")
class ReproduccionesConcurrentesTests(TransactionTestCase):
    def test_parallel_retries_and_distinct_attempts_share_one_daily_bucket(self):
        video = Videos.objects.create(nombre="Video concurrente", video="sample.mp4", visitas=0)
        now = timezone.now()
        repeated, another = uuid4(), uuid4()
        start = Barrier(4)

        def record(attempt):
            try:
                start.wait(timeout=5)
                registrar_intento(video.pk, attempt, now + timedelta(days=1), timezone.localdate(now))
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(record, [repeated, repeated, repeated, another], timeout=15))
        self.assertEqual(IntentoReproduccion.objects.count(), 2)
        self.assertEqual(ReproduccionesDiarias.objects.get(video=video).total, 2)


@override_settings(ACCESS_GATE_ENABLED=False, SFW_ENABLED=False)
class AperturasTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.video = Videos.objects.create(nombre="Video", video="sample.mp4", visitas=14)
        cls.url = reverse("registrar_apertura", args=[cls.video.pk])

    def post(self, token):
        return self.client.post(self.url, {"intento": token})

    def test_each_page_opening_counts_one_click_even_with_retries(self):
        page = self.client.get(self.video.get_absolute_url())
        self.assertContains(page, f'data-apertura-url="{self.url}"')
        token = page.context["reproduccion_token"]
        for _ in range(2):
            self.assertEqual(self.post(token).status_code, 204)
        self.video.refresh_from_db()
        self.assertEqual(self.video.visitas, 15)
        self.assertEqual(ReproduccionesDiarias.objects.get(video=self.video).aperturas, 1)
        # La reproducción del mismo intento usa su propio comprobante y sigue contando.
        play = self.client.post(reverse("registrar_reproduccion", args=[self.video.pk]), {"intento": token})
        self.assertEqual(play.status_code, 204)
        day = ReproduccionesDiarias.objects.get(video=self.video)
        self.assertEqual((day.total, day.aperturas), (1, 1))
        self.assertEqual(self.post(token_reproduccion(self.video.pk)).status_code, 204)
        self.video.refresh_from_db()
        self.assertEqual(self.video.visitas, 16)
        self.assertEqual(ReproduccionesDiarias.objects.get(video=self.video).aperturas, 2)

    def test_invalid_foreign_or_throttled_attempts_do_not_count(self):
        self.assertEqual(self.post("invalid").status_code, 400)
        self.assertEqual(self.post(token_reproduccion(self.video.pk + 1)).status_code, 400)
        with patch("app.reproducciones.is_ratelimited", return_value=True):
            self.assertEqual(self.post(token_reproduccion(self.video.pk)).status_code, 429)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.video.refresh_from_db()
        self.assertEqual(self.video.visitas, 14)


class ReconstruirClicsTests(TestCase):
    def test_dry_run_writes_nothing_and_apply_runs_only_once(self):
        today = timezone.localdate()
        popular = Videos.objects.create(nombre="Popular", video="a.mp4", visitas=10)
        quiet = Videos.objects.create(nombre="Sin reproducciones", video="b.mp4", visitas=3)
        ReproduccionesDiarias.objects.create(video=popular, dia=today, total=7)
        ReproduccionesDiarias.objects.create(video=popular, dia=today - timedelta(days=3), total=5)

        output = StringIO()
        call_command("reconstruir_clics", "--dry-run", stdout=output)
        self.assertIn("Simulación: 1 video(s) recibirían 12 clic(s)", output.getvalue())
        popular.refresh_from_db()
        self.assertEqual(popular.visitas, 10)

        output = StringIO()
        call_command("reconstruir_clics", "--aplicar", stdout=output)
        self.assertIn("Aplicado: 1 video(s) actualizados, 12 clic(s) sumados.", output.getvalue())
        popular.refresh_from_db()
        quiet.refresh_from_db()
        self.assertEqual((popular.visitas, quiet.visitas), (22, 3))

        with self.assertRaisesMessage(CommandError, "ya se aplicó"):
            call_command("reconstruir_clics", "--aplicar", stdout=StringIO())
        call_command("limpiar_intentos_reproduccion", "--aplicar", stdout=StringIO())
        with self.assertRaisesMessage(CommandError, "ya se aplicó"):
            call_command("reconstruir_clics", "--aplicar", stdout=StringIO())
        popular.refresh_from_db()
        self.assertEqual(popular.visitas, 22)
