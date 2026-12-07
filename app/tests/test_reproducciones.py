from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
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
        bucket = ReproduccionesDiarias.objects.create(video=self.video, dia=now.date(), total=2)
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
        expected_one = visitas_estimadas(self.video.pk, 0)
        expected_two = visitas_estimadas(other.pk, 0)
        self.assertGreaterEqual(expected_one, 280)
        self.assertNotEqual(expected_one, expected_two)

        home = self.client.get(reverse("home"))
        play = self.client.get(self.video.get_absolute_url())
        self.assertContains(home, fmt_views(expected_one))
        self.assertContains(play, fmt_views(expected_one))

        # Las reproducciones reales se siguen sumando encima sin alterar la BD real.
        ReproduccionesDiarias.objects.create(video=self.video, dia=timezone.now().date(), total=5)
        self.assertEqual(visitas_estimadas(self.video.pk, 5), expected_one + 5)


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
                registrar_intento(video.pk, attempt, now + timedelta(days=1), now.date())
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(record, [repeated, repeated, repeated, another], timeout=15))
        self.assertEqual(IntentoReproduccion.objects.count(), 2)
        self.assertEqual(ReproduccionesDiarias.objects.get(video=video).total, 2)
