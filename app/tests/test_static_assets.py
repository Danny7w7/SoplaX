import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

from scripts.build_css import OUTPUT, build_bundle


class SharedStylesheetTests(SimpleTestCase):
    def test_generated_stylesheet_is_up_to_date_with_modular_sources(self):
        static_root = settings.BASE_DIR / "static"
        expected, _ = build_bundle(static_root)
        self.assertEqual(
            (static_root / OUTPUT).read_bytes(), expected,
            "Regenera el CSS compartido con python scripts/build_css.py.",
        )

    def test_collectstatic_versions_the_bundle_when_its_content_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source" / OUTPUT
            source.parent.mkdir(parents=True)
            source.write_bytes((settings.BASE_DIR / "static" / OUTPUT).read_bytes())
            storages = {
                **settings.STORAGES,
                "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"},
            }
            with override_settings(
                DEBUG=False, STATIC_ROOT=root / "collected", STATICFILES_DIRS=[root / "source"],
                STATICFILES_FINDERS=["django.contrib.staticfiles.finders.FileSystemFinder"], STORAGES=storages,
            ):
                call_command("collectstatic", interactive=False, verbosity=0)
                first = staticfiles_storage.url(OUTPUT)
                self.assertNotEqual(first, settings.STATIC_URL + OUTPUT)
                self.assertTrue(Path(staticfiles_storage.path(staticfiles_storage.stored_name(OUTPUT))).is_file())

                source.write_bytes(source.read_bytes() + b"\n.bundle-update{color:var(--color-primary)}\n")
                call_command("collectstatic", interactive=False, clear=True, verbosity=0)
                self.assertNotEqual(staticfiles_storage.url(OUTPUT), first)
