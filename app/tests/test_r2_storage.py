from datetime import datetime, timezone
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from botocore.exceptions import ClientError
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command, CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from storages.backends.s3 import S3Storage

from project.media_storage import media_origin, r2_storage_options, s3_storage_options


ENDPOINT = "https://" + "a" * 32 + ".r2.cloudflarestorage.com"
R2_ENV = {
    "R2_BUCKET_NAME": "soplax-test",
    "R2_ENDPOINT_URL": ENDPOINT,
    "R2_ACCESS_KEY_ID": "synthetic-r2-access",
    "R2_SECRET_ACCESS_KEY": "synthetic-r2-secret",
}
STAMP = datetime(2026, 1, 1, tzinfo=timezone.utc)


class MediaStorageConfigurationTests(SimpleTestCase):
    def load_settings(self, environment):
        spec = spec_from_file_location("project._r2_validation_settings", Path(__file__).parents[2] / "project/settings.py")
        module = module_from_spec(spec)
        with patch.dict("os.environ", environment, clear=True):
            spec.loader.exec_module(module)
        return vars(module)

    def test_production_r2_requires_no_aws_configuration_and_local_default_stays_local(self):
        environment = {
            "PYTHON_DOTENV_DISABLED": "1", "DJANGO_ENV": "production",
            "DJANGO_SECRET_KEY": "synthetic-settings-validation-key-at-least-sixty-distinct-characters-2026",
            "DJANGO_ALLOWED_HOSTS": "soplax.example", "DJANGO_PUBLIC_BASE_URL": "https://soplax.example",
            "DB_HOST": "unused.invalid", "DB_NAME": "unused", "DB_USER": "unused", "DB_PASSWORD": "unused",
            "EMAIL_HOST": "unused.invalid", "EMAIL_HOST_USER": "unused", "EMAIL_HOST_PASSWORD": "unused",
            "REDIS_URL": "redis://unused.invalid/0", "SOPLAX_MEDIA_STORAGE": "r2", **R2_ENV,
        }
        configured = self.load_settings(environment)
        self.assertEqual(configured["MEDIA_ORIGIN"], ENDPOINT)
        self.assertEqual(configured["STORAGES"]["default"]["OPTIONS"]["bucket_name"], "soplax-test")
        environment["DJANGO_ENV"] = "development"
        del environment["SOPLAX_MEDIA_STORAGE"]
        configured = self.load_settings(environment)
        self.assertEqual(configured["MEDIA_ORIGIN"], "")
        self.assertNotIn("STORAGES", configured)

    def test_r2_signs_private_urls_without_inheriting_aws_credentials(self):
        options = r2_storage_options(R2_ENV)
        with patch.dict("os.environ", {
            "AWS_SESSION_TOKEN": "foreign-session", "AWS_S3_SESSION_PROFILE": "foreign-profile",
        }), override_settings(AWS_S3_CUSTOM_DOMAIN="foreign.example", AWS_LOCATION="foreign"):
            storage = S3Storage(**options)
            url = urlsplit(storage.url("upload/videos/ejemplo con espacio.mp4"))
            query = parse_qs(url.query, keep_blank_values=True)
            self.assertEqual(url.netloc, urlsplit(ENDPOINT).netloc)
            self.assertEqual(url.path, "/soplax-test/upload/videos/ejemplo%20con%20espacio.mp4")
            self.assertEqual(query["X-Amz-Expires"], ["3600"])
            self.assertIn("/auto/s3/aws4_request", query["X-Amz-Credential"][0])
            self.assertNotIn("X-Amz-Security-Token", query)
            self.assertIsNone(storage.connection.meta.client._request_signer._credentials.token)
            self.assertIsNone(storage.default_acl)
            self.assertFalse(storage.file_overwrite)

    def test_invalid_r2_endpoints_and_missing_credentials_fail_closed(self):
        for endpoint in (ENDPOINT + "/soplax-test", ENDPOINT + "?x=y", ENDPOINT + "#x",
                         ENDPOINT.replace("https:", "http:"), "https://foreign.example",
                         ENDPOINT.replace("https://", "https://user:secret@")):
            with self.subTest(endpoint=endpoint), self.assertRaises(ImproperlyConfigured):
                r2_storage_options({**R2_ENV, "R2_ENDPOINT_URL": endpoint})
        for variable in R2_ENV:
            with self.subTest(variable=variable), self.assertRaises(ImproperlyConfigured):
                r2_storage_options({key: value for key, value in R2_ENV.items() if key != variable})

    def test_existing_s3_region_and_dotted_bucket_addressing_are_preserved(self):
        for bucket, style in (("soplax-test", "virtual"), ("soplax.test", "path")):
            options = s3_storage_options({"AWS_STORAGE_BUCKET_NAME": bucket, "AWS_S3_REGION_NAME": "us-east-1"})
            self.assertEqual(options["endpoint_url"], "https://s3.us-east-1.amazonaws.com")
            self.assertEqual(options["addressing_style"], style)
            self.assertTrue(options["querystring_auth"])
            expected_host = "soplax-test.s3.us-east-1.amazonaws.com" if style == "virtual" else "s3.us-east-1.amazonaws.com"
            self.assertEqual(media_origin(options), "https://" + expected_host)
        with self.assertRaises(ImproperlyConfigured):
            s3_storage_options({"AWS_STORAGE_BUCKET_NAME": "soplax-test", "AWS_S3_REGION_NAME": "auto"})


class R2RenderedMediaTests(TestCase):
    def test_catalog_and_player_use_signed_r2_urls_and_allow_their_origin(self):
        from ..models import Videos

        video = Videos.objects.create(
            nombre="Video sintético", descripcion="Validación de R2", visitas=0,
            video="upload/videos/synthetic.mp4", miniatura="upload/Miniaturas/Premium/synthetic.webp",
            preview="upload/previews/synthetic.mp4",
        )
        storages = {
            "default": {"BACKEND": "storages.backends.s3.S3Storage", "OPTIONS": r2_storage_options(R2_ENV)},
            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
        }
        with override_settings(STORAGES=storages, MEDIA_ORIGIN=ENDPOINT), patch(
            "botocore.client.BaseClient._make_api_call", side_effect=AssertionError("Acceso externo"),
        ):
            for path in (reverse("home"), video.get_absolute_url()):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, ENDPOINT + "/soplax-test/upload/")
                self.assertContains(response, "X-Amz-Expires=3600")
                for directive in ("media-src", "img-src"):
                    policy = next(part for part in response["Content-Security-Policy"].split(";")
                                  if part.strip().startswith(directive))
                    self.assertIn(ENDPOINT, policy)
        video.refresh_from_db()
        self.assertEqual(video.video.name, "upload/videos/synthetic.mp4")


class MemoryBucket:
    """Synthetic S3 API: the source deliberately has no write methods."""

    def __init__(self, files=None):
        self.files = {}
        self.reads = []
        for key, body in (files or {}).items():
            self.files[key] = (body, {
                "ContentLength": len(body), "ETag": '"' + sha256(body).hexdigest() + '"',
                "LastModified": STAMP, "ContentType": "video/mp4", "Metadata": {"owner": "synthetic"},
            })

    def get_paginator(self, operation):
        assert operation == "list_objects_v2"
        return self

    def paginate(self, *, Bucket, Prefix):
        # One object per page exercises pagination.
        for key, (_, head) in self.files.items():
            if key.startswith(Prefix):
                yield {"Contents": [{"Key": key, "Size": head["ContentLength"],
                                      "ETag": head["ETag"], "LastModified": head["LastModified"]}]}

    def head_object(self, *, Bucket, Key):
        if Key not in self.files:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return dict(self.files[Key][1])

    def get_object(self, *, Bucket, Key, IfMatch):
        body, head = self.files[Key]
        if IfMatch != head["ETag"]:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "GetObject")
        self.reads.append(Key)
        return {**head, "Body": BytesIO(body)}


class WritableMemoryBucket(MemoryBucket):
    def __init__(self, files=None):
        super().__init__(files)
        self.writes = []
        self.pending = None
        self.corrupt = False
        self.fail_part = False
        self.race = False

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch, **headers):
        assert IfNoneMatch == "*"
        if Key in self.files or self.race:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        content = Body.read() if hasattr(Body, "read") else Body
        if self.corrupt:
            content = b"x" * len(content)
        self.files[Key] = (content, {
            **headers, "ContentLength": len(content), "ETag": '"destination"', "LastModified": STAMP,
        })
        self.writes.append(Key)

    def create_multipart_upload(self, *, Bucket, Key, **headers):
        self.pending = {"key": Key, "headers": headers, "parts": []}
        return {"UploadId": "synthetic-upload"}

    def upload_part(self, *, Bucket, Key, Body, UploadId, PartNumber):
        if self.fail_part:
            raise ClientError({"Error": {"Code": "SyntheticFailure"}}, "UploadPart")
        self.pending["parts"].append(Body)
        return {"ETag": f'"part-{PartNumber}"'}

    def complete_multipart_upload(self, *, Bucket, Key, UploadId, MultipartUpload, IfNoneMatch):
        self.put_object(Bucket=Bucket, Key=Key, Body=b"".join(self.pending["parts"]),
                        IfNoneMatch=IfNoneMatch, **self.pending["headers"])
        self.pending = None

    def abort_multipart_upload(self, **kwargs):
        self.pending = None


class R2MigrationTests(SimpleTestCase):
    def setUp(self):
        self.source = MemoryBucket({
            "upload/videos/test.mp4": b"synthetic video",
            "upload/Miniaturas/Premium/test.webp": b"synthetic thumbnail",
            "upload/previews/test.mp4": b"synthetic preview",
            "unrelated/private.txt": b"outside scope",
        })
        self.destination = WritableMemoryBucket()
        self.enterContext(patch("app.management.commands.migrar_medios_r2.create_clients",
                                return_value=(self.source, "source-test", self.destination, "destination-test")))

    def run_command(self, *args):
        output = StringIO()
        call_command("migrar_medios_r2", *args, stdout=output)
        return output.getvalue()

    def test_default_and_explicit_dry_run_only_read_metadata(self):
        for arguments in ((), ("--dry-run",)):
            output = self.run_command(*arguments)
            self.assertIn("3 objetos", output)
            self.assertIn("Por copiar: 3", output)
            self.assertEqual(self.destination.files, {})
            self.assertEqual(self.source.reads, [])
            self.assertEqual(self.destination.reads, [])

    def test_apply_verifies_bytes_preserves_keys_headers_and_is_idempotent(self):
        before = dict(self.source.files)
        output = self.run_command("--aplicar")
        self.assertIn("Copiados: 3", output)
        for key, (body, head) in self.destination.files.items():
            self.assertEqual(body, before[key][0])
            self.assertEqual(head["ContentType"], before[key][1]["ContentType"])
            self.assertEqual(head["Metadata"]["owner"], "synthetic")
        applied = dict(self.destination.files)
        self.assertIn("Copiados: 0", self.run_command("--aplicar"))
        self.assertIn("Por copiar: 0", self.run_command("--dry-run"))
        self.assertIn("Verificados: 3", self.run_command("--verificar"))
        self.assertEqual(self.source.files, before)
        self.assertEqual(self.destination.files, applied)
        self.assertEqual(len(self.destination.writes), 3)

    def test_conflict_anywhere_aborts_before_creating_any_object(self):
        key = "upload/previews/test.mp4"
        self.destination = WritableMemoryBucket({key: b"other content"})
        with patch("app.management.commands.migrar_medios_r2.create_clients",
                   return_value=(self.source, "source-test", self.destination, "destination-test")):
            with self.assertRaisesMessage(CommandError, "conflictos"):
                self.run_command("--aplicar")
        self.assertEqual(self.destination.writes, [])

    def test_verification_reports_missing_objects_and_never_copies(self):
        with self.assertRaisesMessage(CommandError, "pendientes"):
            self.run_command("--verificar")
        self.assertEqual(self.destination.writes, [])
        self.assertEqual(self.source.reads, [])

    def test_empty_source_cannot_be_approved_as_a_complete_migration(self):
        self.source.files.clear()
        self.assertIn("0 objetos", self.run_command("--dry-run"))
        for mode in ("--aplicar", "--verificar"):
            with self.subTest(mode=mode), self.assertRaisesMessage(CommandError, "inventario está vacío"):
                self.run_command(mode)
        self.assertEqual(self.destination.writes, [])

    def test_new_source_object_during_copy_requires_another_inventory(self):
        original = self.destination.put_object

        def add_source(**kwargs):
            result = original(**kwargs)
            new = MemoryBucket({"upload/videos/new.mp4": b"new upload"})
            self.source.files.update(new.files)
            return result

        with patch.object(self.destination, "put_object", side_effect=add_source):
            with self.assertRaisesMessage(CommandError, "origen cambió durante"):
                self.run_command("--aplicar")
        self.assertEqual(len(self.destination.writes), 3)
        self.assertIn("Por copiar: 1", self.run_command("--dry-run"))

    def test_corrupt_copy_is_detected_and_not_silently_reused(self):
        self.destination.corrupt = True
        with self.assertRaisesMessage(CommandError, "SHA-256"):
            self.run_command("--aplicar")
        self.destination.corrupt = False
        with self.assertRaisesMessage(CommandError, "SHA-256"):
            self.run_command("--aplicar")
        self.assertEqual(len(self.destination.writes), 1)

    def test_source_changed_after_inventory_is_rejected(self):
        original = self.source.head_object
        calls = 0

        def changed(**kwargs):
            nonlocal calls
            calls += 1
            head = original(**kwargs)
            if calls > 3:
                head["ETag"] = '"changed"'
            return head

        with patch.object(self.source, "head_object", side_effect=changed):
            with self.assertRaisesMessage(CommandError, "origen cambió"):
                self.run_command("--aplicar")
        self.assertEqual(self.destination.writes, [])

    def test_destination_race_cannot_overwrite_existing_data(self):
        self.destination.race = True
        with self.assertRaises(CommandError):
            self.run_command("--aplicar")
        self.assertEqual(self.destination.writes, [])

    def test_multipart_is_create_only_and_failed_parts_are_aborted(self):
        with patch("app.management.commands.migrar_medios_r2.PART_SIZE", 5):
            self.assertIn("Copiados: 3", self.run_command("--aplicar"))
        self.assertIsNone(self.destination.pending)
        self.destination.files.clear()
        self.destination.writes.clear()
        self.destination.fail_part = True
        with patch("app.management.commands.migrar_medios_r2.PART_SIZE", 5):
            with self.assertRaises(CommandError):
                self.run_command("--aplicar")
        self.assertIsNone(self.destination.pending)
        self.assertEqual(self.destination.files, {})

    def test_permission_errors_do_not_mean_an_object_is_absent(self):
        with patch.object(self.destination, "head_object", side_effect=ClientError(
            {"Error": {"Code": "AccessDenied"}}, "HeadObject",
        )), self.assertRaises(CommandError):
            self.run_command("--aplicar")
        self.assertEqual(self.destination.writes, [])

    def test_prefix_cannot_escape_media_scope(self):
        for prefix in ("", "/", "unrelated/", "upload/../"):
            with self.subTest(prefix=prefix), self.assertRaises(CommandError):
                self.run_command("--prefijo", prefix)
