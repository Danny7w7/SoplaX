from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from storages.backends.s3 import S3Storage

from project.media_storage import (
    PUBLIC_MEDIA_CACHE_CONTROL,
    public_r2_storage_options,
    r2_storage_options,
)
from .test_r2_storage import ENDPOINT, MemoryBucket, R2_ENV, WritableMemoryBucket


PUBLIC_CDN = "https://thumbs.soplax.example"
PUBLIC_R2_ENV = {
    **R2_ENV,
    "R2_PUBLIC_MEDIA_BUCKET_NAME": "soplax-thumbs-test",
    "SOPLAX_PUBLIC_THUMBNAIL_BASE_URL": PUBLIC_CDN,
}


class PublicCDNConfigurationTests(SimpleTestCase):
    def load_settings(self, environment):
        spec = spec_from_file_location("project._public_cdn_settings", Path(__file__).parents[2] / "project/settings.py")
        module = module_from_spec(spec)
        with patch.dict("os.environ", environment, clear=True):
            spec.loader.exec_module(module)
        return vars(module)

    def test_public_r2_options_emit_unsigned_cdn_urls_and_immutable_cache_headers(self):
        options = public_r2_storage_options(PUBLIC_R2_ENV, public_base_url=PUBLIC_CDN)
        self.assertFalse(options["querystring_auth"])
        self.assertEqual(options["custom_domain"], "thumbs.soplax.example")
        self.assertEqual(options["url_protocol"], "https:")
        self.assertEqual(options["object_parameters"]["CacheControl"], PUBLIC_MEDIA_CACHE_CONTROL)
        storage = S3Storage(**options)
        self.assertEqual(
            storage.url("upload/Miniaturas/Premium/clip.webp"),
            "https://thumbs.soplax.example/upload/Miniaturas/Premium/clip.webp",
        )
        self.assertEqual(
            storage.url("upload/previews/clip.mp4"),
            "https://thumbs.soplax.example/upload/previews/clip.mp4",
        )

    def test_production_settings_activate_public_media_storage_and_origin_when_configured(self):
        base_env = {
            "PYTHON_DOTENV_DISABLED": "1",
            "DJANGO_ENV": "production",
            "DJANGO_SECRET_KEY": "synthetic-settings-validation-key-at-least-sixty-distinct-characters-2026",
            "DJANGO_ALLOWED_HOSTS": "soplax.example",
            "DJANGO_PUBLIC_BASE_URL": "https://soplax.example",
            "DB_HOST": "unused.invalid",
            "DB_NAME": "unused",
            "DB_USER": "unused",
            "DB_PASSWORD": "unused",
            "EMAIL_HOST": "unused.invalid",
            "EMAIL_HOST_USER": "unused",
            "EMAIL_HOST_PASSWORD": "unused",
            "REDIS_URL": "redis://unused.invalid/0",
            "SOPLAX_MEDIA_STORAGE": "r2",
            **PUBLIC_R2_ENV,
        }
        configured = self.load_settings(base_env)
        self.assertEqual(configured["PUBLIC_MEDIA_ORIGIN"], PUBLIC_CDN)
        self.assertIn("public_media", configured["STORAGES"])
        self.assertEqual(configured["STORAGES"]["public_media"]["OPTIONS"]["bucket_name"], "soplax-thumbs-test")
        self.assertFalse(configured["STORAGES"]["public_media"]["OPTIONS"]["querystring_auth"])

        without_base_url = {k: v for k, v in base_env.items() if k != "SOPLAX_PUBLIC_THUMBNAIL_BASE_URL"}
        pending = self.load_settings(without_base_url)
        self.assertEqual(pending["PUBLIC_MEDIA_ORIGIN"], "")
        self.assertNotIn("public_media", pending["STORAGES"])

        with self.assertRaises(ImproperlyConfigured):
            self.load_settings({**base_env, "SOPLAX_PUBLIC_THUMBNAIL_BASE_URL": "https://thumbs.soplax.example/subpath"})

    def test_same_bucket_for_private_and_public_is_rejected(self):
        from app.management.commands.publicar_medios_publicos import create_clients

        with patch.dict("os.environ", {**R2_ENV, "SOPLAX_MEDIA_STORAGE": "r2", "R2_PUBLIC_MEDIA_BUCKET_NAME": R2_ENV["R2_BUCKET_NAME"]}, clear=True):
            with self.assertRaisesMessage(CommandError, "bucket distinto"):
                create_clients()


class PublicCDNRenderedMediaTests(TestCase):
    def test_thumbnails_and_previews_use_public_cdn_while_full_videos_stay_private_signed(self):
        from ..models import Videos

        video = Videos.objects.create(
            nombre="CDN Video Test",
            descripcion="Stream over public thumbnail CDN.",
            visitas=0,
            video="upload/videos/private-full.mp4",
            miniatura="upload/Miniaturas/Premium/public-thumb.webp",
            preview="upload/previews/public-preview.mp4",
        )
        storages_cfg = {
            "default": {"BACKEND": "storages.backends.s3.S3Storage", "OPTIONS": r2_storage_options(R2_ENV)},
            "public_media": {
                "BACKEND": "storages.backends.s3.S3Storage",
                "OPTIONS": public_r2_storage_options(PUBLIC_R2_ENV, public_base_url=PUBLIC_CDN),
            },
            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
        }
        with override_settings(
            STORAGES=storages_cfg,
            MEDIA_ORIGIN=ENDPOINT,
            PUBLIC_THUMBNAIL_BASE_URL=PUBLIC_CDN,
            PUBLIC_MEDIA_ORIGIN=PUBLIC_CDN,
            SFW_ENABLED=False,
            ADS_ENABLED=False,
            ACCESS_GATE_ENABLED=False,
            DEVTOOLS_GUARD_ENABLED=False,
        ), patch("botocore.client.BaseClient._make_api_call", side_effect=AssertionError("Acceso externo")):
            home = self.client.get(reverse("home"))
            self.assertEqual(home.status_code, 200)
            self.assertContains(home, f"{PUBLIC_CDN}/upload/Miniaturas/Premium/public-thumb.webp")
            self.assertContains(home, f'data-preview-src="{PUBLIC_CDN}/upload/previews/public-preview.mp4"')
            self.assertNotContains(home, f"{ENDPOINT}/soplax-test/upload/Miniaturas/")

            watch = self.client.get(video.get_absolute_url())
            self.assertEqual(watch.status_code, 200)
            html = watch.content.decode()
            self.assertIn(f'poster="{PUBLIC_CDN}/upload/Miniaturas/Premium/public-thumb.webp"', html)
            # Full video stays private and signed on the private R2 endpoint.
            self.assertIn(f"{ENDPOINT}/soplax-test/upload/videos/private-full.mp4", html)
            self.assertIn("X-Amz-Expires=3600", html)
            # JSON-LD includes both stable thumbnailUrl and contentUrl (preview clip).
            self.assertIn(f'"thumbnailUrl":["{PUBLIC_CDN}/upload/Miniaturas/Premium/public-thumb.webp"]', html)
            self.assertIn(f'"contentUrl":"{PUBLIC_CDN}/upload/previews/public-preview.mp4"', html)
            for directive in ("img-src", "media-src"):
                part = next(item for item in watch["Content-Security-Policy"].split(";") if item.strip().startswith(directive))
                self.assertIn(PUBLIC_CDN, part)
                self.assertIn(ENDPOINT, part)


class PublishPublicMediaCommandTests(SimpleTestCase):
    def setUp(self):
        self.source = MemoryBucket({
            "upload/videos/private.mp4": b"full private video must stay private",
            "derechos-privados/expediente.pdf": b"private legal pdf",
            "upload/Miniaturas/Premium/one.webp": b"webp bytes",
            "upload/previews/one.mp4": b"short preview bytes",
        })
        self.destination = WritableMemoryBucket()
        self.enterContext(
            patch(
                "app.management.commands.publicar_medios_publicos.create_clients",
                return_value=(self.source, "soplax-private", self.destination, "soplax-thumbs"),
            )
        )

    def run_command(self, *args):
        output = StringIO()
        call_command("publicar_medios_publicos", *args, stdout=output)
        return output.getvalue()

    def test_dry_run_only_lists_thumbnails_and_previews_and_never_touches_private_videos(self):
        output = self.run_command("--dry-run")
        self.assertIn("2 objetos", output)
        self.assertIn("upload/Miniaturas/Premium/one.webp", output)
        self.assertIn("upload/previews/one.mp4", output)
        self.assertNotIn("upload/videos/private.mp4", output)
        self.assertNotIn("derechos-privados/expediente.pdf", output)
        self.assertEqual(self.destination.files, {})
        self.assertEqual(self.source.reads, [])

    def test_r2_subsecond_list_timestamp_matches_whole_second_head_timestamp(self):
        # Cloudflare R2 ListObjectsV2 returns milliseconds while HeadObject HTTP headers truncate to whole seconds.
        original_paginate = self.source.paginate

        def paginate_with_ms(*, Bucket, Prefix):
            for page in original_paginate(Bucket=Bucket, Prefix=Prefix):
                for item in page["Contents"]:
                    item["LastModified"] = item["LastModified"].replace(microsecond=483000)
                yield page

        with patch.object(self.source, "paginate", side_effect=paginate_with_ms):
            output = self.run_command("--dry-run")
        self.assertIn("2 objetos", output)
        self.assertIn("Por copiar: 2", output)

    def test_apply_sets_immutable_cache_control_content_types_verifies_sha256_and_is_idempotent(self):
        output = self.run_command("--aplicar")
        self.assertIn("Copiados: 2", output)
        self.assertEqual(set(self.destination.files.keys()), {
            "upload/Miniaturas/Premium/one.webp",
            "upload/previews/one.mp4",
        })
        _, thumb_head = self.destination.files["upload/Miniaturas/Premium/one.webp"]
        _, prev_head = self.destination.files["upload/previews/one.mp4"]
        self.assertEqual(thumb_head["ContentType"], "image/webp")
        self.assertEqual(prev_head["ContentType"], "video/mp4")
        self.assertEqual(thumb_head["CacheControl"], PUBLIC_MEDIA_CACHE_CONTROL)
        self.assertEqual(prev_head["CacheControl"], PUBLIC_MEDIA_CACHE_CONTROL)

        # Idempotent re-run and --verificar
        self.assertIn("Copiados: 0", self.run_command("--aplicar"))
        self.assertIn("verificados: 2", self.run_command("--verificar"))

    def test_solo_miniaturas_scope_excludes_previews(self):
        output = self.run_command("--aplicar", "--solo-miniaturas")
        self.assertIn("Copiados: 1", output)
        self.assertEqual(set(self.destination.files.keys()), {"upload/Miniaturas/Premium/one.webp"})

    def test_corrupt_copy_and_conflicts_fail_closed(self):
        self.destination.corrupt = True
        with self.assertRaisesMessage(CommandError, "SHA-256"):
            self.run_command("--aplicar")

        self.destination = WritableMemoryBucket({"upload/Miniaturas/Premium/one.webp": b"conflict"})
        with patch(
            "app.management.commands.publicar_medios_publicos.create_clients",
            return_value=(self.source, "soplax-private", self.destination, "soplax-thumbs"),
        ):
            with self.assertRaisesMessage(CommandError, "conflictos"):
                self.run_command("--aplicar")
        self.assertEqual(self.destination.writes, [])
