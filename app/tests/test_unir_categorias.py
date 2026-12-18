import json
import tempfile
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils.translation import override

from ..metadata_import import category_indexes
from ..metadata_models import nombre_normalizado
from ..models import Categoria, RedireccionCategoria, ReferenciaMetadatos, Videos


@override_settings(
    PUBLIC_BASE_URL="https://soplax.example", SFW_ENABLED=False, ADS_ENABLED=False, ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False, GOOGLE_TAG_MANAGER_ENABLED=False, HOME_ADS={}, PLAY_ADS={},
    PREROLL_VAST_URL="", PAUSE_AD_VAST_URL="", POPUNDER_ENABLED=False,
)
class UnirCategoriasTests(TestCase):
    def setUp(self):
        self.pareja = Categoria.objects.create(nombre="Pareja", alias_marcadores="Beso")
        self.couple = Categoria.objects.create(nombre="Couple", nombre_es="En pareja")
        self.trio = Categoria.objects.create(nombre="Trío")
        self.v1 = Videos.objects.create(nombre="One", video="qa/1.mp4", visitas=0)
        self.v2 = Videos.objects.create(nombre="Two", video="qa/2.mp4", visitas=0)
        self.v1.categorias.add(self.pareja)
        self.v2.categorias.add(self.pareja, self.couple)
        self.ref = ReferenciaMetadatos.objects.create(
            proveedor="theporndb", tipo=ReferenciaMetadatos.Tipo.ETIQUETA, identificador="t1", nombre="Pareja",
            categoria=self.pareja,
        )
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.plan = {
            "unir": [{"origen": "pareja", "destino": "couple"}],
            "renombrar": [
                {"slug": "trio", "nuevo_slug": "threesome", "nombre": "Threesome", "nombre_es": "Trío"},
                {"slug": "couple", "nombre_es": "Pareja"},
            ],
        }

    def _run(self, data, *flags):
        path = Path(self.tmp.name) / "plan.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        out = StringIO()
        call_command("unir_categorias", str(path), *flags, stdout=out)
        return out.getvalue()

    def test_dry_run_changes_nothing(self):
        self.assertIn("Simulación: 1 uniones y 2 renombres", self._run(self.plan))
        self.assertTrue(Categoria.objects.filter(slug="pareja").exists())
        self.assertFalse(RedireccionCategoria.objects.exists())

    def test_apply_merges_renames_and_redirects(self):
        self._run(self.plan, "--aplicar")
        self.assertFalse(Categoria.objects.filter(slug="pareja").exists())
        self.couple.refresh_from_db()
        self.assertEqual(set(self.couple.videos.values_list("pk", flat=True)), {self.v1.pk, self.v2.pk})
        self.assertEqual((self.couple.nombre_es, self.couple.alias_marcadores), ("Pareja", "Beso"))
        self.ref.refresh_from_db()
        self.assertEqual(self.ref.categoria_id, self.couple.pk)
        self.trio.refresh_from_db()
        self.assertEqual((self.trio.slug, self.trio.nombre, self.trio.nombre_es), ("threesome", "Threesome", "Trío"))

        for language, old, new in (
            ("en", "/en/categories/pareja/", "/en/categories/couple/"),
            ("es", "/es/categorias/pareja/", "/es/categorias/couple/"),
            ("en", "/en/categories/trio/?page=2", "/en/categories/threesome/?page=2"),
        ):
            with self.subTest(path=old):
                response = self.client.get(old)
                self.assertEqual(response.status_code, 301)
                self.assertEqual(response["Location"], new)
        self.assertEqual(self.client.get("/en/categories/threesome/").status_code, 200)
        self.assertEqual(self.client.get("/en/categories/missing/").status_code, 404)
        with override("es"):
            self.assertEqual(self.client.get(self.couple.get_absolute_url()).status_code, 200)

    def test_importer_maps_retired_names_to_destination(self):
        self._run(self.plan, "--aplicar")
        categories, exact = category_indexes()
        self.assertEqual(categories[nombre_normalizado("Pareja")], [self.couple])
        self.assertEqual(exact["pareja"].pk, self.couple.pk)
        self.assertEqual(exact["trío"].pk, self.trio.pk)

    def test_invalid_file_aborts_everything(self):
        bad = {"unir": [{"origen": "pareja", "destino": "couple"}, {"origen": "couple", "destino": "trio"}]}
        with self.assertRaisesMessage(CommandError, "no se aplicó nada"):
            self._run(bad, "--aplicar")
        self.assertTrue(Categoria.objects.filter(slug="pareja").exists())
