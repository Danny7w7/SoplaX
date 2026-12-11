from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from ..models import Estudio, RecursoMetadato, ReferenciaMetadatos, Videos
from ..theporndb import ThePornDBError


LOGO = "https://cdn.theporndb.net/sites/aa/logo/logo.png"
FETCH = "app.management.commands.copiar_retratos_theporndb.fetch_portrait"
PUBLIC = override_settings(
    SFW_ENABLED=False, ADS_ENABLED=False, ACCESS_GATE_ENABLED=False, DEVTOOLS_GUARD_ENABLED=False,
    GOOGLE_TAG_MANAGER_ENABLED=False, HOME_ADS={}, PLAY_ADS={}, PREROLL_VAST_URL="", PAUSE_AD_VAST_URL="",
    POPUNDER_ENABLED=False,
)


def transparent_png(size=(600, 200)):
    with BytesIO() as output, Image.new("RGBA", size, (255, 255, 255, 0)) as image:
        image.save(output, "PNG")
        return output.getvalue()


class CopiarLogosTests(TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=self.dir))
        self.studio = Estudio.objects.create(nombre="Estudio Uno", estado="aprobado")
        self.reference = ReferenciaMetadatos.objects.create(
            proveedor="theporndb", tipo="estudio", identificador="5f1d0a4e-sitio", estudio=self.studio,
        )
        self.logo = RecursoMetadato.objects.create(
            estudio=self.studio, referencia=self.reference, tipo="logo", url_origen=LOGO,
        )
        # El póster no es un logo: el comando no lo toca.
        RecursoMetadato.objects.create(
            estudio=self.studio, referencia=self.reference, tipo="portada", url_origen="https://cdn.theporndb.net/sites/aa/poster/p.jpg",
        )
        retired = Estudio.objects.create(nombre="Retirado", estado="retirado")
        RecursoMetadato.objects.create(estudio=retired, tipo="logo", url_origen=LOGO)

    def run_command(self, *args):
        out, err = StringIO(), StringIO()
        call_command("copiar_logos_theporndb", *args, stdout=out, stderr=err)
        return out.getvalue(), err.getvalue()

    def test_simulation_is_read_only(self):
        with patch(FETCH) as fetch:
            out, _ = self.run_command("--dry-run")
        fetch.assert_not_called()
        self.assertIn(LOGO, out)
        self.assertIn("Simulación: 1 logos por copiar", out)
        self.assertFalse(RecursoMetadato.objects.exclude(archivo="").exists())

    def test_apply_copies_transparent_logo_once(self):
        with patch(FETCH, return_value=transparent_png()) as fetch:
            out, err = self.run_command("--aplicar", "--pausa", "0")
        fetch.assert_called_once_with(LOGO, max_bytes=fetch.call_args.kwargs["max_bytes"])
        self.assertEqual(err, "")
        self.logo.refresh_from_db()
        self.assertEqual((self.logo.estado, self.logo.autorizacion), ("aprobado", "ThePornDB · 5f1d0a4e-sitio"))
        with self.logo.archivo.open("rb") as file, Image.open(file) as image:
            self.assertEqual((image.format, image.mode), ("WEBP", "RGBA"))
        self.assertIn("Aplicado: 1 logos copiados", out)

        with patch(FETCH) as again:
            out, _ = self.run_command("--aplicar")
        again.assert_not_called()
        self.assertIn("Estudios sin logo revisados: 0", out)

    def test_failures_are_reported_and_leave_the_logo_pending(self):
        with patch(FETCH, side_effect=ThePornDBError("El CDN de ThePornDB respondió con HTTP 404.")):
            out, err = self.run_command("--aplicar", "--pausa", "0")
        self.assertIn("HTTP 404", err)
        self.assertIn("Fallos: 1", out)
        self.logo.refresh_from_db()
        self.assertEqual((self.logo.estado, self.logo.archivo.name), ("pendiente", ""))

    @PUBLIC
    def test_directory_and_studio_page_show_the_logo(self):
        Videos.objects.create(nombre="Escena", video="qa/v.mp4", visitas=0, estudio=self.studio)
        Videos.objects.create(nombre="Otra", video="qa/w.mp4", visitas=0, estudio=Estudio.objects.create(nombre="Sin Logo", estado="aprobado"))
        with patch(FETCH, return_value=transparent_png()):
            self.run_command("--aplicar", "--pausa", "0")
        self.logo.refresh_from_db()

        response = self.client.get(reverse("studios_index"))
        self.assertContains(response, 'class="hub-card__cover hub-card__cover--logo"', count=2)
        self.assertContains(response, self.logo.archivo.name)
        self.assertContains(response, '<span class="hub-card__initial">S</span>', html=True)
        detail = self.client.get(self.studio.get_absolute_url())
        self.assertContains(detail, 'class="hub-header__logo"')
        self.assertContains(detail, self.logo.archivo.name)
