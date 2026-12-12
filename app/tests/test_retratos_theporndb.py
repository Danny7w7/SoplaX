from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from ..models import Actor, RecursoMetadato, ReferenciaMetadatos, Videos
from ..theporndb import ThePornDBError


MAIN = "https://cdn.theporndb.net/performer/aa/poster/principal.jpg"
THUMB = "https://cdn.theporndb.net/performer/aa/poster/c/principal-thumb.jpg"


def jpeg(size=(400, 600)):
    with BytesIO() as output, Image.new("RGB", size, "purple") as image:
        image.save(output, "JPEG")
        return output.getvalue()


class CopiarRetratosTests(TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=self.dir))
        self.actor = Actor.objects.create(nombre="Perfil Uno", estado="aprobado")
        self.reference = ReferenciaMetadatos.objects.create(
            proveedor="theporndb", tipo="actor", identificador="bcdd0de2-c8af-4236-af87-63924aff899a", actor=self.actor,
        )
        self.thumb = RecursoMetadato.objects.create(
            actor=self.actor, referencia=self.reference, tipo="retrato", url_origen=THUMB, variante="miniatura",
        )
        self.main = RecursoMetadato.objects.create(
            actor=self.actor, referencia=self.reference, tipo="retrato", url_origen=MAIN,
        )
        self.retired = Actor.objects.create(nombre="Retirado", estado="retirado")
        RecursoMetadato.objects.create(actor=self.retired, tipo="retrato", url_origen=MAIN)

    def run_command(self, *args):
        out, err = StringIO(), StringIO()
        call_command("copiar_retratos_theporndb", *args, stdout=out, stderr=err)
        return out.getvalue(), err.getvalue()

    def test_simulation_is_read_only(self):
        with patch("app.management.commands.copiar_retratos_theporndb.fetch_portrait") as fetch:
            out, _ = self.run_command("--dry-run")
        fetch.assert_not_called()
        self.assertIn(MAIN, out)
        self.assertIn("Simulación: 1 retratos por copiar", out)
        self.assertFalse(RecursoMetadato.objects.exclude(archivo="").exists())

    def test_apply_copies_main_image_falls_back_and_skips_actors_with_portrait(self):
        calls = []

        def fetch(url, *, max_bytes):
            calls.append(url)
            if url == MAIN:
                raise ThePornDBError("El CDN de ThePornDB respondió con HTTP 404.")
            return jpeg()

        with patch("app.management.commands.copiar_retratos_theporndb.fetch_portrait", side_effect=fetch):
            out, err = self.run_command("--aplicar", "--pausa", "0")
        self.assertEqual(calls, [MAIN, THUMB])
        self.assertEqual(err, "")
        self.thumb.refresh_from_db()
        self.main.refresh_from_db()
        self.assertEqual(self.thumb.estado, "aprobado")
        self.assertEqual(self.thumb.autorizacion, "ThePornDB · bcdd0de2-c8af-4236-af87-63924aff899a")
        with self.thumb.archivo.open("rb") as file, Image.open(file) as image:
            self.assertEqual(image.format, "WEBP")
        self.assertEqual((self.main.estado, self.main.archivo.name), ("pendiente", ""))
        self.assertIn("Aplicado: 1 retratos copiados", out)

        with patch("app.management.commands.copiar_retratos_theporndb.fetch_portrait") as again:
            out, _ = self.run_command("--aplicar")
        again.assert_not_called()
        self.assertIn("Actores sin foto revisados: 0", out)

    @override_settings(
        SFW_ENABLED=False, ADS_ENABLED=False, ACCESS_GATE_ENABLED=False, DEVTOOLS_GUARD_ENABLED=False,
        GOOGLE_TAG_MANAGER_ENABLED=False, HOME_ADS={}, PLAY_ADS={}, PREROLL_VAST_URL="", PAUSE_AD_VAST_URL="",
        POPUNDER_ENABLED=False,
    )
    def test_directory_and_profile_show_the_copied_portrait(self):
        Videos.objects.create(nombre="Escena", video="qa/v.mp4", visitas=0).actores.add(self.actor)
        bare = Actor.objects.create(nombre="Sin Foto", estado="aprobado")
        Videos.objects.create(nombre="Otra", video="qa/w.mp4", visitas=0).actores.add(bare)
        with patch("app.management.commands.copiar_retratos_theporndb.fetch_portrait", return_value=jpeg()):
            self.run_command("--aplicar", "--pausa", "0")
        self.main.refresh_from_db()
        portrait = self.main.archivo.name

        # Sin género los perfiles solo aparecen en la pestaña «Todos».
        response = self.client.get(reverse("actors_index"), {"show": "all"})
        self.assertContains(response, 'class="hub-card__cover hub-card__cover--portrait"', count=2)
        self.assertContains(response, portrait)
        self.assertContains(response, '<span class="hub-card__initial">S</span>', html=True)
        self.assertContains(self.client.get(self.actor.get_absolute_url()), portrait)
