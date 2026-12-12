import json
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from ..metadata_models import ReferenciaMetadatos
from ..models import Actor, EstadoRevision, ReproduccionesDiarias, Videos
from ..theporndb import gender
from .test_seo import HeadParser
from .test_theporndb import ACTOR_ID, SCENE_ID, scene_response


@override_settings(
    PUBLIC_BASE_URL="https://soplax.example",
    SFW_ENABLED=False,
    ADS_ENABLED=False,
    ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False,
    GOOGLE_TAG_MANAGER_ENABLED=False,
    HOME_ADS={},
    PLAY_ADS={},
    PREROLL_VAST_URL="",
    PAUSE_AD_VAST_URL="",
    POPUNDER_ENABLED=False,
)
class ActorDirectoryTabsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        def performer(name, genero, videos, visitas=0):
            actor = Actor.objects.create(nombre=name, genero=genero, estado=EstadoRevision.APROBADO)
            for number in range(videos):
                video = Videos.objects.create(nombre=f"{name} {number}", video=f"qa/{name}-{number}.mp4", visitas=visitas)
                video.actores.add(actor)
            return actor

        # El actor con más escenas encabezaba el directorio; ahora vive en su pestaña.
        cls.man = performer("Marco Steel", Actor.Genero.HOMBRE, videos=5)
        cls.most_videos = performer("Ava Prime", Actor.Genero.MUJER, videos=3)
        cls.most_viewed = performer("Zoe Star", Actor.Genero.MUJER, videos=1, visitas=900)
        cls.alphabetical = performer("bella Moon", Actor.Genero.MUJER, videos=2)
        cls.unknown = performer("Sin Dato", "", videos=4)
        cls.trans = performer("Tess Nova", Actor.Genero.TRANS, videos=1)
        # Las reproducciones registradas también cuentan para Popular.
        ReproduccionesDiarias.objects.create(video=cls.alphabetical.videos.first(), dia=date(2026, 12, 1), total=600)

    def setUp(self):
        cache.clear()

    def names(self, response):
        return [actor.nombre for actor in response.context["items"]]

    def test_default_view_lists_only_actresses_by_popularity(self):
        response = self.client.get(reverse("actors_index"))
        self.assertEqual(self.names(response), ["Zoe Star", "bella Moon", "Ava Prime"])
        html = response.content.decode()
        self.assertIn('aria-current="page">Actresses</a>', html)
        self.assertIn('aria-current="true">Popular</a>', html)
        head = HeadParser(html)
        self.assertEqual(head.matching("meta", "name", "robots"), [])
        self.assertEqual(
            head.matching("link", "rel", "canonical"),
            [{"rel": "canonical", "href": "https://soplax.example/en/actors/"}],
        )

    def test_men_and_all_tabs(self):
        men = self.client.get(reverse("actors_index"), {"show": "men"})
        self.assertEqual(self.names(men), ["Marco Steel"])
        everyone = self.client.get(reverse("actors_index"), {"show": "all", "sort": "videos"})
        self.assertEqual(
            self.names(everyone), ["Marco Steel", "Sin Dato", "Ava Prime", "bella Moon", "Tess Nova", "Zoe Star"],
        )
        head = HeadParser(everyone.content.decode())
        self.assertEqual(head.matching("meta", "name", "robots"), [{"name": "robots", "content": "noindex, follow"}])
        self.assertEqual(head.matching("link", "rel", "canonical"), [])

    def test_sort_options_keep_the_tab_and_ignore_unknown_values(self):
        by_name = self.client.get(reverse("actors_index"), {"sort": "name"})
        self.assertEqual(self.names(by_name), ["Ava Prime", "bella Moon", "Zoe Star"])
        by_videos = self.client.get(reverse("actors_index"), {"sort": "videos"})
        self.assertEqual(self.names(by_videos), ["Ava Prime", "bella Moon", "Zoe Star"])
        fallback = self.client.get(reverse("actors_index"), {"show": "x", "sort": "y"})
        self.assertEqual(self.names(fallback), ["Zoe Star", "bella Moon", "Ava Prime"])

        html = self.client.get(reverse("actors_index"), {"show": "men", "sort": "name"}).content.decode()
        self.assertIn('href="/en/actors/?show=men&amp;sort=videos"', html)
        self.assertIn('href="/en/actors/?sort=name"', html)
        self.assertIn('<input type="hidden" name="show" value="men">', html)
        self.assertIn('<input type="hidden" name="sort" value="name">', html)

    def test_search_stays_inside_the_tab(self):
        response = self.client.get(reverse("actors_index"), {"q": "a"})
        self.assertNotIn("Marco Steel", self.names(response))
        response = self.client.get(reverse("actors_index"), {"q": "Marco", "show": "men"})
        self.assertEqual(self.names(response), ["Marco Steel"])
        self.assertContains(response, 'href="/en/actors/?show=men">Clear</a>')


class GeneroThePornDBTests(TestCase):
    def test_maps_provider_labels(self):
        self.assertEqual(gender("Female"), "mujer")
        self.assertEqual(gender(" male "), "hombre")
        self.assertEqual(gender("Transgender Female"), "trans")
        self.assertEqual(gender("Trans-Male"), "trans")
        self.assertEqual(gender("Non Binary"), "")
        self.assertEqual(gender(None), "")

    def test_scene_import_fills_an_empty_gender_and_keeps_a_local_one(self):
        actor = Actor.objects.create(nombre="AnaA")
        video = Videos.objects.create(nombre="Título local", video="upload/videos/synthetic.mp4", visitas=0)
        video.actores.add(actor)
        payload = scene_response()
        payload["data"]["performers"][0]["parent"]["extras"]["gender"] = "Female"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "response.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            args = dict(video=video.pk, titulo_esperado=video.nombre, escena=SCENE_ID, archivo=path, stdout=StringIO())
            call_command("importar_theporndb", "--aplicar", **args)
            actor.refresh_from_db()
            self.assertEqual(actor.genero, Actor.Genero.MUJER)
            self.assertEqual(ReferenciaMetadatos.objects.get(actor=actor).datos["genero"], "mujer")

            Actor.objects.filter(pk=actor.pk).update(genero=Actor.Genero.TRANS)
            call_command("importar_theporndb", "--aplicar", **args)
            actor.refresh_from_db()
            self.assertEqual(actor.genero, Actor.Genero.TRANS)


class RellenarGeneroTests(TestCase):
    def setUp(self):
        self.stored = Actor.objects.create(nombre="Guardada", estado=EstadoRevision.APROBADO)
        self.remote = Actor.objects.create(nombre="Remoto", estado=EstadoRevision.APROBADO)
        self.manual = Actor.objects.create(nombre="Sin fuente", estado=EstadoRevision.APROBADO)
        self.marked = Actor.objects.create(nombre="Marcado", genero=Actor.Genero.HOMBRE, estado=EstadoRevision.APROBADO)
        for actor, identifier, datos in (
            (self.stored, ACTOR_ID, {"genero": "mujer"}),
            (self.remote, "remote-uuid", {}),
            (self.marked, "marked-uuid", {"genero": "mujer"}),
        ):
            ReferenciaMetadatos.objects.create(
                proveedor="theporndb", tipo="actor", identificador=identifier, actor=actor, datos=datos,
                estado=EstadoRevision.APROBADO,
            )

    def run_command(self, *flags):
        output = StringIO()
        call_command("rellenar_genero_actores", *flags, stdout=output, stderr=StringIO())
        return output.getvalue()

    def test_dry_run_uses_stored_data_without_writing(self):
        output = self.run_command("--sin-api")
        self.assertIn("«Guardada»: se marcaría como Mujer", output)
        self.assertIn("«Remoto»: ThePornDB no indica un género claro", output)
        self.assertNotIn("Marcado", output)
        self.assertEqual(Actor.objects.exclude(genero="").count(), 1)

    def test_apply_queries_the_api_only_when_needed_and_never_overwrites(self):
        with (
            patch.dict("os.environ", {"THEPORNDB_API_TOKEN": "token"}),
            patch("app.management.commands.rellenar_genero_actores.read_performer",
                  return_value={"datos": {"genero": "hombre"}}) as read,
        ):
            output = self.run_command("--aplicar", "--pausa", "0")
        read.assert_called_once_with("remote-uuid", token="token")
        self.stored.refresh_from_db()
        self.remote.refresh_from_db()
        self.marked.refresh_from_db()
        self.manual.refresh_from_db()
        self.assertEqual((self.stored.genero, self.remote.genero), ("mujer", "hombre"))
        self.assertEqual(self.marked.genero, "hombre")
        self.assertEqual(self.manual.genero, "")
        self.assertIn("Mujer: 1, Hombre: 1, Trans: 0", output)
        self.assertIn("quedan sin género para marcar a mano: 1", output)

    def test_api_requires_a_token(self):
        with patch.dict("os.environ", {"THEPORNDB_API_TOKEN": ""}), self.assertRaises(CommandError):
            self.run_command("--aplicar")
