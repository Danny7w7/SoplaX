from datetime import timedelta

from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from ..models import ReproduccionesDiarias, Usuario, Videos
from ..studio_rendimiento import _nice_ceiling, bar_chart, change_label, points_label


class RendimientoTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Usuario.objects.create_superuser("admin", "admin@example.com", "clave-segura-123")
        cls.staff = Usuario.objects.create_user("staff", "staff@example.com", "clave-segura-123", is_staff=True)
        cls.today = timezone.localdate()
        cls.yesterday = cls.today - timedelta(days=1)
        cls.top = Videos.objects.create(nombre="Top", video="a.mp4", visitas=40, duracion_segundos=600)
        cls.rising = Videos.objects.create(nombre="En alza", video="b.mp4", visitas=0)
        cls.idle = Videos.objects.create(nombre="Quieto", video="c.mp4", visitas=5)
        plays = [
            (cls.top, 0, 6), (cls.top, 3, 4), (cls.top, 40, 20),
            (cls.rising, 1, 3),
            (cls.idle, 45, 9),
        ]
        for video, days_ago, total in plays:
            ReproduccionesDiarias.objects.create(video=video, dia=cls.today - timedelta(days=days_ago), total=total)
        # Los clics diarios empiezan ayer: los días anteriores no tienen datos de clics.
        ReproduccionesDiarias.objects.filter(video=cls.rising, dia=cls.yesterday).update(aperturas=5)
        ReproduccionesDiarias.objects.filter(video=cls.top, dia=cls.today).update(aperturas=9)


class RendimientoAccessTests(RendimientoTestCase):
    def test_requires_permission_to_view_videos(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("studio_performance")).status_code, 403)
        self.assertEqual(self.client.get(reverse("studio_performance_video", args=[self.top.pk])).status_code, 403)
        self.staff.user_permissions.add(Permission.objects.get(codename="view_videos"))
        self.assertEqual(self.client.get(reverse("studio_performance")).status_code, 200)

    def test_menu_and_dashboard_link_to_the_panel(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("studio_dashboard"))
        self.assertContains(response, f'href="{reverse("studio_performance")}"', count=2)
        self.assertContains(response, "Ver rendimiento")


class RendimientoOverviewTests(RendimientoTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def test_kpis_and_ranking_for_the_default_period(self):
        response = self.client.get(reverse("studio_performance"))
        kpis = response.context["kpis"]
        self.assertEqual((kpis["periodo"], kpis["anterior"]), (13, 29))
        self.assertEqual(kpis["variacion"], "−55 %")
        # Clics del período: solo hay registro desde ayer, así que no se comparan con el período anterior.
        self.assertEqual((kpis["clics"], kpis["clics_variacion"], kpis["clics_parciales"]), (14, None, True))
        # Conversión con las reproducciones de los días medidos: 9 de 14 clics.
        self.assertEqual((kpis["conversion"], kpis["conversion_variacion"]), (64, "—"))
        self.assertEqual((kpis["activos"], kpis["videos"], kpis["activos_cuota"]), (2, 3, 67))
        self.assertEqual(kpis["referencia"]["mejor"], (self.today, 6, 9))
        history = response.context["history"]
        self.assertEqual((history["total"], history["clics"], history["tasa"]), (42, 45, 93))
        highlights = response.context["highlights"]
        self.assertEqual((highlights["top"], highlights["top_cuota"]), (self.top, 77))
        self.assertEqual((highlights["riser"], highlights["riser_variacion"]), (self.rising, "Nuevo"))
        rows = response.context["rows"]
        self.assertEqual([row["video"].nombre for row in rows], ["Top", "En alza", "Quieto"])
        self.assertEqual([row["puesto"] for row in rows], [1, 2, None])
        self.assertEqual([row["variacion"] for row in rows], ["−50 %", "Nuevo", "−100 %"])
        self.assertEqual([row["conversion"] for row in rows], [67, 60, None])
        self.assertEqual([row["barra"] for row in rows], ["100.0", "30.0", "0.0"])
        self.assertEqual(rows[0]["cuota"], 77)
        series = response.context["series"]
        self.assertEqual(len(series), 30)
        self.assertEqual(series[-1], (self.today, 6, 9))
        self.assertEqual(series[-2], (self.yesterday, 3, 5))
        self.assertIsNone(series[-3][2])
        self.assertContains(response, "perf-chart__clicks-line")
        self.assertContains(response, "Los clics por día se registran desde el")
        self.assertContains(response, "Últimos 30 días")
        self.assertContains(response, "frente a los 30 días anteriores")

    def test_today_compares_with_yesterday(self):
        response = self.client.get(reverse("studio_performance"), {"dias": "1"})
        self.assertTrue(response.context["period"].is_today)
        kpis = response.context["kpis"]
        self.assertEqual((kpis["periodo"], kpis["anterior"], kpis["variacion"]), (6, 3, "+100 %"))
        self.assertEqual((kpis["clics"], kpis["clics_anterior"], kpis["clics_variacion"]), (9, 5, "+80 %"))
        self.assertEqual((kpis["conversion"], kpis["conversion_variacion"]), (67, "+7 pts"))
        # Un día normal: 7 reproducciones en los 6 días anteriores.
        self.assertEqual((kpis["referencia"]["media"], kpis["referencia"]["ritmo"]), (1, 600))
        # La gráfica no se queda en una barra: muestra la última semana.
        self.assertEqual(len(response.context["series"]), 7)
        self.assertEqual(response.context["highlights"]["riser"], self.top)
        self.assertContains(response, "frente a ayer")
        self.assertContains(response, "Un día normal")
        self.assertContains(response, ">Hoy</a>")

    def test_period_order_search_and_invalid_parameters(self):
        response = self.client.get(reverse("studio_performance"), {"dias": "7"})
        self.assertEqual(response.context["kpis"]["periodo"], 13)
        self.assertEqual(len(response.context["series"]), 7)
        response = self.client.get(reverse("studio_performance"), {"dias": "999", "orden": "nada"})
        self.assertEqual((response.context["period"].days, response.context["order"]), (30, "periodo"))
        response = self.client.get(reverse("studio_performance"), {"orden": "variacion"})
        self.assertEqual([row["video"].nombre for row in response.context["rows"]], ["En alza", "Top", "Quieto"])
        response = self.client.get(reverse("studio_performance"), {"orden": "clics"})
        self.assertEqual([row["video"].nombre for row in response.context["rows"]], ["Top", "En alza", "Quieto"])
        response = self.client.get(reverse("studio_performance"), {"orden": "total"})
        self.assertEqual([row["video"].nombre for row in response.context["rows"]], ["Top", "Quieto", "En alza"])
        response = self.client.get(reverse("studio_performance"), {"q": "alza"})
        self.assertEqual([row["video"].nombre for row in response.context["rows"]], ["En alza"])
        response = self.client.get(reverse("studio_performance"), {"q": "nadie"})
        self.assertContains(response, "Ningún video coincide")

    def test_paginates_videos(self):
        Videos.objects.bulk_create(Videos(nombre=f"Extra {n}", video="x.mp4", visitas=0) for n in range(30))
        response = self.client.get(reverse("studio_performance"), {"page": "2"})
        self.assertEqual(len(response.context["rows"]), 8)


class RendimientoVideoTests(RendimientoTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def test_video_detail(self):
        response = self.client.get(reverse("studio_performance_video", args=[self.top.pk]))
        kpis = response.context["kpis"]
        self.assertEqual((kpis["periodo"], kpis["anterior"], kpis["variacion"]), (10, 20, "−50 %"))
        self.assertEqual((kpis["puesto"], kpis["ranqueados"], kpis["cuota"]), (1, 2, "76,9"))
        self.assertEqual((kpis["mejor"].total, kpis["mejor"].dia), (6, self.today))
        self.assertEqual((kpis["activos"], kpis["clics"], kpis["conversion"]), (2, 9, 67))
        history = response.context["history"]
        self.assertEqual((history["total"], history["clics"], history["tasa"]), (30, 40, 75))
        self.assertEqual(history["mejor"].total, 20)
        # Media del catálogo: 13 reproducciones entre 3 videos publicados.
        self.assertEqual((kpis["media_catalogo"], kpis["versus"]), ("4,3", "+131 %"))
        self.assertContains(response, "Top")
        self.assertContains(response, "Récord diario")

    def test_video_detail_today(self):
        response = self.client.get(reverse("studio_performance_video", args=[self.top.pk]), {"dias": "1"})
        kpis = response.context["kpis"]
        self.assertEqual((kpis["periodo"], kpis["anterior"], kpis["variacion"]), (6, 0, "Nuevo"))
        self.assertEqual((kpis["clics"], kpis["clics_variacion"]), (9, "Nuevo"))
        self.assertEqual(kpis["media_previa"], "0,7")
        self.assertEqual(len(response.context["series"]), 7)
        self.assertNotContains(response, "Días con reproducciones")

    def test_video_without_plays_shows_empty_state(self):
        silent = Videos.objects.create(nombre="Silencio", video="d.mp4", visitas=0)
        response = self.client.get(reverse("studio_performance_video", args=[silent.pk]))
        self.assertEqual(response.context["kpis"]["puesto"], None)
        self.assertContains(response, "Sin reproducciones válidas ni clics en los últimos 30 días")
        self.assertEqual(self.client.get(reverse("studio_performance_video", args=[9999])).status_code, 404)


class RendimientoHelpersTests(TestCase):
    def test_axis_ceiling_splits_into_four_round_steps(self):
        self.assertEqual([_nice_ceiling(value) for value in (0, 3, 5, 9, 137, 1001)], [4, 4, 8, 12, 200, 1200])

    def test_change_labels(self):
        self.assertEqual([change_label(*pair) for pair in ((5, 0), (0, 0), (10, 10), (15, 10))],
                         ["Nuevo", "—", "Sin cambio", "+50 %"])
        self.assertEqual([points_label(*pair) for pair in ((60, 67), (67, 60), (5, 5), (5, None))],
                         ["+7 pts".replace("+", "−"), "+7 pts", "Sin cambio", "—"])

    def test_chart_draws_plays_as_bars_and_clicks_as_a_line_with_gaps(self):
        today = timezone.localdate()
        chart = bar_chart([
            (today - timedelta(days=3), 2, None), (today - timedelta(days=2), 0, 4),
            (today - timedelta(days=1), 3, None), (today, 8, 10),
        ])
        self.assertEqual(chart["bars"][1]["path"], "")
        self.assertIn("Q", chart["bars"][3]["path"])
        # Los días sin datos de clics cortan la línea en dos tramos.
        self.assertEqual(chart["clicks_line"].count("M"), 2)
        self.assertEqual(len(chart["clicks_points"]), 2)
        self.assertEqual((chart["bars"][3]["rate"], chart["bars"][0]["rate"]), (80, None))
        self.assertEqual(chart["ticks"][-1]["value"], 12)
