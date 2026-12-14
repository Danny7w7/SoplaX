from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.admin.models import ADDITION, LogEntry
from django.contrib.auth.models import Permission
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from ..models import Actor, Categoria, EstadoRevision, Idioma, MarcadorVideo, Postura, Usuario, Videos
from ..video_durations import VideoDurationError, VideoProbe
from ..video_uploads import VideoManagementForm, validate_thumbnail_upload


MP4_HEADER = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isommp42"


class VideoUploadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        permission = Permission.objects.get(content_type__app_label="app", codename="add_videos")
        change_permission = Permission.objects.get(content_type__app_label="app", codename="change_videos")
        cls.publisher = Usuario.objects.create_user(username="publisher", is_staff=True)
        cls.publisher.user_permissions.add(permission, change_permission)
        cls.viewer = Usuario.objects.create_user(username="viewer", is_staff=True)
        cls.member = Usuario.objects.create_user(username="member")
        cls.member.user_permissions.add(permission)

    def setUp(self):
        self.media_root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(
            MEDIA_ROOT=self.media_root,
            STORAGES={
                "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
            },
        ))
        self.storage = storages["default"]
        self.upload_url = reverse("admin:app_videos_add")
        self.probe_duration = self.enterContext(patch(
            "app.video_uploads.read_uploaded_video_probe", return_value=VideoProbe(487, False),
        ))

    def upload_data(self, **overrides):
        with BytesIO() as thumbnail, Image.new("RGB", (64, 36), "purple") as image:
            image.save(thumbnail, "WEBP")
            image_bytes = thumbnail.getvalue()
        return {
            "nombre": "Video de prueba",
            "descripcion": "Descripción para el catálogo",
            "es_premium": "on",
            "video": SimpleUploadedFile("video.mp4", MP4_HEADER, content_type="video/mp4"),
            "miniatura": SimpleUploadedFile("miniatura.webp", image_bytes, content_type="image/webp"),
            "_publish": "1",
            **overrides,
        }

    def saved_files(self):
        return sorted(
            path.relative_to(self.media_root).as_posix()
            for path in self.media_root.rglob("*")
            if path.is_file()
        )

    def assert_no_publication(self):
        self.assertFalse(Videos.objects.exists())
        self.assertFalse(LogEntry.objects.exists())

    def test_marker_entry_is_available_in_both_upload_forms(self):
        self.publisher.user_permissions.add(Permission.objects.get(codename="add_marcadorvideo"))
        self.client.force_login(self.publisher)
        for path in (reverse("video_manager_add"), self.upload_url):
            with self.subTest(path=path):
                self.assertContains(self.client.get(path), "Marcadores de tiempo")
                response = self.client.post(path, self.upload_data(**{
                    "marcadores-TOTAL_FORMS": "1", "marcadores-INITIAL_FORMS": "0",
                    "marcadores-0-titulo": "Introducción", "marcadores-0-inicio": "0", "marcadores-0-fin": "30",
                }))
                self.assertEqual(response.status_code, 302)
        self.assertEqual(MarcadorVideo.objects.filter(titulo="Introducción", inicio=0, fin=30).count(), 2)
        self.assertFalse(Videos.objects.publicos().exists())

    def test_marker_edit_preserves_source_and_requires_review_after_a_change(self):
        self.publisher.user_permissions.add(Permission.objects.get(codename="change_marcadorvideo"))
        self.client.force_login(self.publisher)
        video = Videos.objects.create(nombre="Archivo local", descripcion="Grabación de prueba", visitas=0,
                                      video="upload/videos/local.mp4", duracion_segundos=45)
        marker = video.marcadores.create(titulo="Entrada", inicio=3, fin=8, identificador="12",
                                         estado=EstadoRevision.APROBADO, archivo_validado=video.video.name)
        url = reverse("video_manager_edit", args=[video.pk])
        self.assertContains(self.client.get(url), 'value="Entrada"')
        data = {
            "nombre": video.nombre, "descripcion": video.descripcion, "es_premium": "on", "marcadores-TOTAL_FORMS": "1",
            "marcadores-INITIAL_FORMS": "1", "marcadores-0-id": str(marker.pk), "marcadores-0-video": str(video.pk),
            "marcadores-0-titulo": "Entrada corregida", "marcadores-0-inicio": "5", "marcadores-0-fin": "44",
        }
        invalid = self.client.post(url, {**data, "marcadores-0-fin": "46"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                                   HTTP_ACCEPT="application/json")
        self.assertEqual(invalid.status_code, 422)
        self.assertIn("marcadores-0-fin", invalid.json()["errors"])
        marker.refresh_from_db()
        self.assertEqual(marker.estado, EstadoRevision.APROBADO)

        self.assertRedirects(self.client.post(url, data), reverse("video_manager"))
        marker.refresh_from_db()
        self.assertEqual((marker.titulo, marker.inicio, marker.fin), ("Entrada corregida", 5, 44))
        self.assertEqual((marker.identificador, marker.estado, marker.archivo_validado), ("12", "pendiente", ""))

    def test_upload_requires_staff_and_add_permission(self):
        login_url = reverse("admin:login")
        self.assertRedirects(self.client.get(self.upload_url), f"{login_url}?next={self.upload_url}")
        self.client.force_login(self.member)
        response = self.client.post(self.upload_url, self.upload_data())
        self.assertRedirects(response, f"{login_url}?next={self.upload_url}")
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(self.upload_url).status_code, 403)
        self.assertEqual(self.client.post(self.upload_url, self.upload_data()).status_code, 403)
        self.assert_no_publication()
        self.assertEqual(self.saved_files(), [])

    def test_upload_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.publisher)
        self.assertEqual(client.post(self.upload_url, self.upload_data()).status_code, 403)
        self.assert_no_publication()
        self.assertEqual(self.saved_files(), [])

    def test_staff_can_stage_video_with_catalog_metadata(self):
        self.client.force_login(self.publisher)
        category = Categoria.objects.create(nombre="Categoría de prueba")
        actor = Actor.objects.create(nombre="Intérprete de prueba")
        language = Idioma.objects.create(nombre="Español")
        position = Postura.objects.create(nombre="Postura de prueba")
        data = self.upload_data(
            categorias=[category.pk],
            actores=[actor.pk],
            idioma=language.pk,
            posturas=[position.pk],
            visitas=99,
        )
        response = self.client.post(self.upload_url, data, follow=True)

        self.assertRedirects(response, self.upload_url)
        video = Videos.objects.get()
        self.assertEqual(video.nombre, "Video de prueba")
        self.assertEqual(video.descripcion, "Descripción para el catálogo")
        self.assertTrue(video.es_premium)
        self.assertEqual(video.visitas, 0)
        self.assertEqual(video.duracion_segundos, 487)
        self.assertEqual(video.idioma, language)
        self.assertCountEqual(video.categorias.all(), [category])
        self.assertCountEqual(video.actores.all(), [actor])
        self.assertCountEqual(video.posturas.all(), [position])
        self.assertRegex(video.video.name, r"^upload/videos/[0-9a-f]{32}\.mp4$")
        self.assertEqual(video.miniatura.name, "upload/Miniaturas/Premium/video-de-prueba.webp")
        self.assertCountEqual(self.saved_files(), [video.video.name, video.miniatura.name])
        with video.video.open("rb") as uploaded:
            self.assertEqual(uploaded.read(), MP4_HEADER)
        with video.miniatura.open("rb") as uploaded, Image.open(uploaded) as thumbnail:
            self.assertEqual(thumbnail.size, (64, 36))
        entry = LogEntry.objects.get()
        self.assertEqual(entry.user_id, self.publisher.pk)
        self.assertEqual(entry.action_flag, ADDITION)
        self.assertEqual(entry.object_id, str(video.pk))
        self.assertContains(response, "para revisión")
        self.assertEqual(video.derechos.estado, "pendiente")
        self.assertEqual(self.client.get(video.get_absolute_url()).status_code, 404)

    def test_staff_can_publish_nonpremium_thumbnail_to_its_folder(self):
        self.client.force_login(self.publisher)
        response = self.client.post(self.upload_url, self.upload_data(es_premium=""))

        self.assertRedirects(response, self.upload_url)
        video = Videos.objects.get()
        self.assertFalse(video.es_premium)
        self.assertEqual(video.miniatura.name, "upload/Miniaturas/NoPremium/video-de-prueba.webp")

    def test_video_manager_stores_the_duration_on_upload(self):
        self.client.force_login(self.publisher)
        response = self.client.post(reverse("video_manager_add"), self.upload_data())

        self.assertRedirects(response, reverse("video_manager"))
        self.assertEqual(Videos.objects.get().duracion_segundos, 487)

    def test_vertical_uploads_join_the_vertical_category_in_admin_and_studio(self):
        self.client.force_login(self.publisher)
        self.probe_duration.return_value = VideoProbe(487, True)
        category = Categoria.objects.create(nombre="Categoría de prueba")
        for url in (self.upload_url, reverse("video_manager_add")):
            with self.subTest(url=url):
                self.client.post(url, self.upload_data(categorias=[category.pk]))
                video = Videos.objects.latest("pk")
                self.assertCountEqual(video.categorias.values_list("slug", flat=True), ["categoria-de-prueba", "vertical"])
        self.assertEqual(Categoria.objects.filter(slug="vertical").count(), 1)

    def test_replacing_with_a_vertical_video_adds_the_category_in_both_editors(self):
        self.client.force_login(self.publisher)
        self.probe_duration.return_value = VideoProbe(60, True)
        for route in ("video_manager_edit", "admin:app_videos_change"):
            with self.subTest(route=route):
                video = Videos.objects.create(
                    nombre="Video existente", descripcion="Descripción del video",
                    miniatura="upload/Miniaturas/Premium/test.webp",
                    video=self.storage.save("upload/videos/old.mp4", ContentFile(MP4_HEADER)), visitas=0,
                )
                self.client.post(reverse(route, args=[video.pk]), {
                    "nombre": video.nombre, "descripcion": video.descripcion, "es_premium": "on",
                    "video": SimpleUploadedFile("replacement.mp4", MP4_HEADER, content_type="video/mp4"),
                    "visitas": video.visitas, "_save": "Guardar",
                })
                self.assertEqual(list(video.categorias.values_list("slug", flat=True)), ["vertical"])

    def test_horizontal_uploads_stay_out_of_the_vertical_category(self):
        self.client.force_login(self.publisher)
        self.client.post(reverse("video_manager_add"), self.upload_data())

        self.assertFalse(Videos.objects.get().categorias.exists())
        self.assertFalse(Categoria.objects.filter(slug="vertical").exists())

    def test_replacing_a_video_updates_its_duration_in_both_editors(self):
        self.client.force_login(self.publisher)
        self.probe_duration.return_value = VideoProbe(3725, False)
        for route, redirect in (
            ("video_manager_edit", "video_manager"),
            ("admin:app_videos_change", "admin:app_videos_changelist"),
        ):
            with self.subTest(route=route):
                old_file = self.storage.save("upload/videos/old.mp4", ContentFile(MP4_HEADER))
                video = Videos.objects.create(
                    nombre="Video existente",
                    descripcion="Descripción del video",
                    miniatura="upload/Miniaturas/Premium/test.webp",
                    video=old_file,
                    duracion_segundos=487,
                    visitas=0,
                )
                response = self.client.post(reverse(route, args=[video.pk]), {
                    "nombre": video.nombre,
                    "descripcion": video.descripcion,
                    "es_premium": "on",
                    "video": SimpleUploadedFile("replacement.mp4", MP4_HEADER, content_type="video/mp4"),
                    "visitas": video.visitas,
                    "_save": "Guardar",
                })

                self.assertRedirects(response, reverse(redirect))
                video.refresh_from_db()
                self.assertNotEqual(video.video.name, old_file)
                self.assertEqual(video.duracion_segundos, 3725)
                self.assertTrue(self.storage.exists(video.video.name))

    def test_metadata_edit_preserves_duration_backfilled_during_the_edit(self):
        self.client.force_login(self.publisher)
        video = Videos.objects.create(
            nombre="Video heredado",
            descripcion="Descripción antigua",
            miniatura="upload/Miniaturas/Premium/test.webp",
            video="upload/videos/video.mp4",
            visitas=0,
        )
        original_clean = VideoManagementForm.clean

        def clean_with_backfill(form):
            Videos.objects.filter(pk=video.pk).update(duracion_segundos=487)
            return original_clean(form)

        with patch.object(VideoManagementForm, "clean", clean_with_backfill):
            response = self.client.post(reverse("video_manager_edit", args=[video.pk]), {
                "nombre": video.nombre,
                "descripcion": "Descripción nueva",
                "es_premium": "on",
            })

        self.assertRedirects(response, reverse("video_manager"))
        video.refresh_from_db()
        self.assertEqual(video.descripcion, "Descripción nueva")
        self.assertEqual(video.duracion_segundos, 487)
        self.probe_duration.assert_not_called()

    def test_changing_tier_converts_and_moves_legacy_thumbnail(self):
        self.client.force_login(self.publisher)
        with BytesIO() as thumbnail, Image.new("RGB", (72, 40), "purple") as image:
            image.save(thumbnail, "JPEG")
            old_thumbnail = self.storage.save("upload/photos/legacy.jpg", ContentFile(thumbnail.getvalue()))
        video = Videos.objects.create(
            nombre="Video heredado",
            descripcion="Miniatura antigua",
            miniatura=old_thumbnail,
            video="upload/videos/video.mp4",
            duracion_segundos=487,
            visitas=0,
        )

        response = self.client.post(
            reverse("video_manager_edit", args=[video.pk]),
            {
                "nombre": video.nombre,
                "descripcion": video.descripcion,
                "es_premium": "",
                "idioma": "",
            },
        )

        self.assertRedirects(response, reverse("video_manager"))
        video.refresh_from_db()
        self.assertFalse(video.es_premium)
        self.assertEqual(video.duracion_segundos, 487)
        self.assertEqual(video.miniatura.name, "upload/Miniaturas/NoPremium/video-heredado.webp")
        self.assertFalse(self.storage.exists(old_thumbnail))
        with video.miniatura.open("rb") as uploaded, Image.open(uploaded) as image:
            self.assertEqual(image.format, "WEBP")
            self.assertEqual(image.size, (72, 40))

    def test_rejects_invalid_file_contents_without_writes(self):
        self.client.force_login(self.publisher)
        data = self.upload_data(
            video=SimpleUploadedFile("video.mp4", b"invalid video", content_type="video/mp4"),
            miniatura=SimpleUploadedFile("thumbnail.webp", b"invalid image", content_type="image/webp"),
        )
        response = self.client.post(self.upload_url, data)

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.context["form"].errors, ["video", "miniatura"])
        self.assert_no_publication()
        self.assertEqual(self.saved_files(), [])

    def test_unreadable_duration_is_reported_before_upload_writes(self):
        self.client.force_login(self.publisher)
        self.probe_duration.side_effect = VideoDurationError("No se pudo leer la duración del MP4.")

        response = self.client.post(self.upload_url, self.upload_data())

        self.assertEqual(response.status_code, 200)
        self.assertIn("video", response.context["form"].errors)
        self.assert_no_publication()
        self.assertEqual(self.saved_files(), [])

    def thumbnail_upload(self, image_format="JPEG", dimensions=(1920, 1080), *, color="purple"):
        extension = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}[image_format]
        with BytesIO() as content, Image.new("RGB", dimensions, color) as image:
            image.save(content, image_format, quality=100)
            return SimpleUploadedFile(f"miniatura.{extension}", content.getvalue(), content_type=f"image/{extension}")

    def test_new_thumbnails_are_named_after_the_title_and_compressed_to_webp(self):
        self.client.force_login(self.publisher)
        for index, url in enumerate((self.upload_url, reverse("video_manager_add"))):
            for image_format in ("JPEG", "PNG", "WEBP"):
                with self.subTest(url=url, image_format=image_format):
                    upload = self.thumbnail_upload(image_format)
                    original_size = upload.size
                    response = self.client.post(url, self.upload_data(
                        nombre=f"Vídeo de prueba {image_format} {index}", miniatura=upload,
                    ))
                    self.assertEqual(response.status_code, 302)
                    video = Videos.objects.latest("pk")
                    self.assertEqual(video.miniatura.name, f"upload/Miniaturas/Premium/video-de-prueba-{image_format.lower()}-{index}.webp")
                    with video.miniatura.open("rb") as saved, Image.open(saved) as image:
                        self.assertEqual(image.format, "WEBP")
                        self.assertEqual(image.size, (960, 540))
                    if image_format == "JPEG":
                        self.assertLess(video.miniatura.size, original_size)

    def test_thumbnail_names_are_safe_and_fit_the_storage_field(self):
        self.client.force_login(self.publisher)
        for title, expected in (("../Café / Viaje_2026!", "cafe-viaje-2026"), ("🔥✨", "video"), ("á" * 100, None)):
            with self.subTest(title=title):
                response = self.client.post(self.upload_url, self.upload_data(nombre=title))
                self.assertEqual(response.status_code, 302)
                key = Videos.objects.latest("pk").miniatura.name
                self.assertLessEqual(len(key), Videos._meta.get_field("miniatura").max_length)
                self.assertRegex(key, r"^upload/Miniaturas/Premium/[a-z0-9-]+\.webp$")
                if expected:
                    self.assertEqual(key, f"upload/Miniaturas/Premium/{expected}.webp")

    def test_duplicate_titles_preserve_the_existing_thumbnail(self):
        self.client.force_login(self.publisher)
        self.assertEqual(self.client.post(self.upload_url, self.upload_data()).status_code, 302)
        first = Videos.objects.get()
        with self.storage.open(first.miniatura.name, "rb") as saved:
            original = saved.read()
        response = self.client.post(reverse("video_manager_add"), self.upload_data(
            miniatura=self.thumbnail_upload(color="green"),
        ))
        self.assertEqual(response.status_code, 302)
        second = Videos.objects.latest("pk")
        self.assertNotEqual(first.miniatura.name, second.miniatura.name)
        self.assertTrue(second.miniatura.name.startswith("upload/Miniaturas/Premium/video-de-prueba"))
        with self.storage.open(first.miniatura.name, "rb") as unchanged:
            self.assertEqual(unchanged.read(), original)
        self.assertCountEqual(self.saved_files(), [first.video.name, first.miniatura.name, second.video.name, second.miniatura.name])

    def test_replacing_thumbnails_in_both_editors_converts_and_uses_the_new_title(self):
        self.client.force_login(self.publisher)
        for route in ("video_manager_edit", "admin:app_videos_change"):
            with self.subTest(route=route):
                video = Videos.objects.create(
                    nombre="Video original", descripcion="Original", visitas=126,
                    video="upload/videos/old.mp4", miniatura="upload/photos/old.jpg", duracion_segundos=25,
                )
                response = self.client.post(reverse(route, args=[video.pk]), {
                    "nombre": f"Nuevo título {video.pk}", "descripcion": "Editado", "es_premium": "on",
                    "miniatura": self.thumbnail_upload("PNG"), "visitas": "126", "_save": "1",
                })
                self.assertEqual(response.status_code, 302)
                video.refresh_from_db()
                self.assertEqual(video.miniatura.name, f"upload/Miniaturas/Premium/nuevo-titulo-{video.pk}.webp")
                self.assertEqual((video.video.name, video.visitas, video.duracion_segundos), ("upload/videos/old.mp4", 126, 25))
                with video.miniatura.open("rb") as saved, Image.open(saved) as image:
                    self.assertEqual(image.format, "WEBP")
                    self.assertEqual(image.size, (960, 540))

    def test_failed_replacement_preserves_original_named_thumbnail(self):
        self.client.force_login(self.publisher)
        self.client.post(self.upload_url, self.upload_data())
        video = Videos.objects.get()
        original_key = video.miniatura.name
        before = {name: (self.media_root / name).read_bytes() for name in self.saved_files()}
        with patch("app.video_uploads.VideoManagementForm._save_m2m", side_effect=DatabaseError("failure")), self.assertLogs():
            response = self.client.post(reverse("video_manager_edit", args=[video.pk]), {
                "nombre": video.nombre, "descripcion": video.descripcion, "es_premium": "on",
                "miniatura": self.thumbnail_upload(),
            })
        self.assertEqual(response.status_code, 200)
        video.refresh_from_db()
        self.assertEqual(video.miniatura.name, original_key)
        self.assertEqual({name: (self.media_root / name).read_bytes() for name in self.saved_files()}, before)

    def test_s3_receives_the_named_webp_key_content_and_mime_type(self):
        from storages.backends.s3 import S3Storage

        self.client.force_login(self.publisher)
        storage = S3Storage(bucket_name="thumbnail-validation", file_overwrite=False)
        writes = []

        def save(name, content):
            writes.append((name, content.read(), content.content_type))
            return name

        with (
            patch.object(Videos._meta.get_field("miniatura"), "storage", storage),
            patch.object(storage, "exists", return_value=False),
            patch.object(storage, "_save", side_effect=save),
        ):
            response = self.client.post(self.upload_url, self.upload_data(miniatura=self.thumbnail_upload()))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(writes), 1)
        name, content, content_type = writes[0]
        self.assertEqual(name, "upload/Miniaturas/Premium/video-de-prueba.webp")
        self.assertEqual(content_type, "image/webp")
        with Image.open(BytesIO(content)) as image:
            self.assertEqual((image.format, image.size), ("WEBP", (960, 540)))

    def test_png_transparency_and_jpeg_orientation_survive_conversion(self):
        with BytesIO() as source, Image.new("RGBA", (64, 36), (20, 40, 60, 0)) as image:
            image.save(source, "PNG")
            result = validate_thumbnail_upload(SimpleUploadedFile("alpha.png", source.getvalue()))
        with Image.open(result) as image:
            self.assertEqual(image.format, "WEBP")
            self.assertEqual(image.getchannel("A").getextrema(), (0, 0))
        with BytesIO() as source, Image.new("RGB", (1200, 600), "purple") as image:
            exif = Image.Exif()
            exif[274] = 6
            image.save(source, "JPEG", exif=exif)
            result = validate_thumbnail_upload(SimpleUploadedFile("rotated.jpg", source.getvalue()))
        with Image.open(result) as image:
            self.assertEqual((image.format, image.size), ("WEBP", (270, 540)))

    def test_all_thumbnail_forms_explain_the_supported_formats_and_conversion(self):
        self.client.force_login(self.publisher)
        video = Videos.objects.create(nombre="Prueba", descripcion="", visitas=0)
        for url in (
            self.upload_url, reverse("video_manager_add"),
            reverse("video_manager_edit", args=[video.pk]),
            reverse("admin:app_videos_change", args=[video.pk]),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp"')
                self.assertContains(response, "se optimiza a WebP")

    def test_unsupported_oversized_and_animated_thumbnails_are_rejected_in_both_editors(self):
        self.client.force_login(self.publisher)
        with BytesIO() as source, Image.new("RGB", (32, 18), "purple") as image:
            image.save(source, "GIF")
            gif = source.getvalue()
        with BytesIO() as source, Image.new("RGB", (32, 18), "purple") as image, Image.new("RGB", (32, 18), "green") as second:
            image.save(source, "WEBP", save_all=True, append_images=[second], duration=100, loop=0)
            animated = source.getvalue()
        for route in ("video_manager_edit", "admin:app_videos_change"):
            video = Videos.objects.create(
                nombre="Conservar", descripcion="Original", video="original.mp4",
                miniatura="original.webp", visitas=42,
            )
            for content in (b"not an image", gif, animated, self.thumbnail_upload("PNG", (4097, 16)).read()):
                with self.subTest(route=route, size=len(content)):
                    response = self.client.post(reverse(route, args=[video.pk]), {
                        "nombre": video.nombre, "descripcion": "Intento", "visitas": "42", "es_premium": "on",
                        "miniatura": SimpleUploadedFile("fake.jpg", content, content_type="image/jpeg"),
                    })
                    self.assertEqual(response.status_code, 200)
                    form = response.context.get("form") or response.context["adminform"].form
                    self.assertIn("miniatura", form.errors)
                    video.refresh_from_db()
                    self.assertEqual((video.descripcion, video.miniatura.name), ("Original", "original.webp"))
                    self.assertEqual(self.saved_files(), [])

    def test_storage_error_cleans_only_files_from_the_failed_upload(self):
        self.client.force_login(self.publisher)
        existing_name = self.storage.save("upload/videos/existing.mp4", ContentFile(MP4_HEADER))
        real_save = self.storage.save
        writes = []

        def fail_after_second_write(name, content, *args, **kwargs):
            writes.append(real_save(name, content, *args, **kwargs))
            if len(writes) == 2:
                raise OSError("Simulated storage failure")
            return writes[-1]

        with patch.object(self.storage, "save", side_effect=fail_after_second_write), self.assertLogs():
            response = self.client.post(self.upload_url, self.upload_data())

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].non_field_errors())
        self.assertEqual(len(writes), 2)
        self.assert_no_publication()
        self.assertEqual(self.saved_files(), [existing_name])
        with self.storage.open(existing_name, "rb") as existing:
            self.assertEqual(existing.read(), MP4_HEADER)

    def test_failed_audit_rolls_back_publication_and_removes_files(self):
        self.client.force_login(self.publisher)
        with (
            patch("app.admin.VideosAdmin.log_addition", side_effect=DatabaseError("Simulated audit failure")),
            self.assertLogs(),
        ):
            response = self.client.post(self.upload_url, self.upload_data())

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].non_field_errors())
        self.assert_no_publication()
        self.assertEqual(self.saved_files(), [])

    def post_with_progress(self, url, data, *, client=None):
        return (client or self.client).post(
            url,
            data,
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

    def test_admin_progress_upload_confirms_only_after_publication_and_audit(self):
        self.client.force_login(self.publisher)
        response = self.post_with_progress(self.upload_url, self.upload_data())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "redirect_url": self.upload_url})
        self.assertIn("no-store", response["Cache-Control"])
        video = Videos.objects.get()
        self.assertTrue(self.storage.exists(video.video.name))
        self.assertTrue(self.storage.exists(video.miniatura.name))
        self.assertEqual(LogEntry.objects.get().object_id, str(video.pk))
        self.assertContains(self.client.get(response.json()["redirect_url"]), "para revisión")

    def test_studio_progress_upload_confirms_saved_video(self):
        self.client.force_login(self.publisher)
        response = self.post_with_progress(reverse("video_manager_add"), self.upload_data())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "redirect_url": reverse("video_manager")})
        self.assertIn("no-store", response["Cache-Control"])
        video = Videos.objects.get()
        self.assertEqual(video.duracion_segundos, 487)
        self.assertTrue(self.storage.exists(video.video.name))
        self.assertTrue(self.storage.exists(video.miniatura.name))

    def test_progress_validation_errors_preserve_the_publication_boundary(self):
        self.client.force_login(self.publisher)
        for url in (self.upload_url, reverse("video_manager_add")):
            with self.subTest(url=url):
                data = self.upload_data(video=SimpleUploadedFile("video.mp4", b"invalid"))
                response = self.post_with_progress(url, data)

                self.assertEqual(response.status_code, 422)
                self.assertFalse(response.json()["ok"])
                self.assertIn("video", response.json()["errors"])
                self.assertIn("no-store", response["Cache-Control"])
                self.assert_no_publication()
                self.assertEqual(self.saved_files(), [])

    def test_progress_storage_failure_is_reported_without_saved_video(self):
        self.client.force_login(self.publisher)
        for url in (self.upload_url, reverse("video_manager_add")):
            with self.subTest(url=url), patch.object(self.storage, "save", side_effect=OSError("storage unavailable")), self.assertLogs():
                response = self.post_with_progress(url, self.upload_data())

                self.assertEqual(response.status_code, 422)
                self.assertFalse(response.json()["ok"])
                self.assertIn("__all__", response.json()["errors"])
                self.assert_no_publication()
                self.assertEqual(self.saved_files(), [])

    def test_progress_header_does_not_bypass_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.publisher)
        for url in (self.upload_url, reverse("video_manager_add")):
            with self.subTest(url=url):
                response = self.post_with_progress(url, self.upload_data(), client=client)
                self.assertEqual(response.status_code, 403)
                self.assert_no_publication()
                self.assertEqual(self.saved_files(), [])

    def test_progress_header_does_not_bypass_permissions(self):
        self.client.force_login(self.viewer)
        for url in (self.upload_url, reverse("video_manager_add")):
            with self.subTest(url=url):
                self.assertEqual(self.post_with_progress(url, self.upload_data()).status_code, 403)
                self.assert_no_publication()
                self.assertEqual(self.saved_files(), [])

    def test_progress_replacements_work_in_both_editors(self):
        self.client.force_login(self.publisher)
        for route, destination in (
            ("video_manager_edit", "video_manager"),
            ("admin:app_videos_change", "admin:app_videos_changelist"),
        ):
            with self.subTest(route=route):
                video = Videos.objects.create(
                    nombre="Video existente", descripcion="Original", visitas=126,
                    video="upload/videos/old.mp4", miniatura="upload/Miniaturas/Premium/old.webp",
                    duracion_segundos=25,
                )
                response = self.post_with_progress(reverse(route, args=[video.pk]), {
                    "nombre": video.nombre, "descripcion": "Editado", "es_premium": "on",
                    "video": SimpleUploadedFile("new.mp4", MP4_HEADER, content_type="video/mp4"),
                    "visitas": "126", "_save": "1",
                })

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"ok": True, "redirect_url": reverse(destination)})
                video.refresh_from_db()
                self.assertEqual(video.visitas, 126)
                self.assertEqual(video.descripcion, "Editado")
                self.assertEqual(video.duracion_segundos, 487)
                self.assertNotEqual(video.video.name, "upload/videos/old.mp4")
                self.assertTrue(self.storage.exists(video.video.name))

    def test_editors_use_one_title_and_preserve_an_omitted_release_duration(self):
        self.client.force_login(self.publisher)
        for route in ("video_manager_edit", "admin:app_videos_change"):
            with self.subTest(route=route):
                video = Videos.objects.create(
                    nombre="Video existente", descripcion="Descripción del catálogo", visitas=0,
                    video="upload/videos/old.mp4", miniatura="upload/Miniaturas/Premium/old.webp",
                    duracion_segundos=25, duracion_original_segundos=24,
                )
                url = reverse(route, args=[video.pk])
                edit = self.client.get(url)
                self.assertContains(edit, 'name="nombre"', count=1)
                self.assertNotContains(edit, 'name="titulo_original"')
                payload = {
                    "nombre": video.nombre, "descripcion": "Versión editada", "es_premium": "on",
                    "visitas": "0", "_save": "1",
                }
                self.assertEqual(self.client.post(url, payload).status_code, 302)
                video.refresh_from_db()
                self.assertEqual(video.nombre, "Video existente")
                self.assertEqual(video.duracion_original_segundos, 24)
                self.assertEqual(video.descripcion, "Versión editada")

                response = self.client.post(url, {
                    **payload, "nombre": "Título revisado", "titulo_original": "Campo de una versión anterior",
                    "duracion_original_segundos": "28",
                })
                self.assertEqual(response.status_code, 302)
                video.refresh_from_db()
                self.assertEqual(video.nombre, "Título revisado")
                self.assertEqual(video.duracion_original_segundos, 28)
                self.assertEqual(video.duracion_segundos, 25)

    def test_progress_replacement_validation_does_not_modify_original(self):
        self.client.force_login(self.publisher)
        video = Videos.objects.create(
            nombre="Video existente", descripcion="Original", visitas=126,
            video="upload/videos/old.mp4", miniatura="upload/Miniaturas/Premium/old.webp", duracion_segundos=25,
        )
        for route in ("video_manager_edit", "admin:app_videos_change"):
            with self.subTest(route=route):
                response = self.post_with_progress(reverse(route, args=[video.pk]), {
                    "nombre": video.nombre, "descripcion": "Intento", "es_premium": "on", "visitas": "126",
                    "video": SimpleUploadedFile("new.mp4", b"invalid", content_type="video/mp4"),
                })

                self.assertEqual(response.status_code, 422)
                self.assertIn("video", response.json()["errors"])
                video.refresh_from_db()
                self.assertEqual(video.descripcion, "Original")
                self.assertEqual(video.video.name, "upload/videos/old.mp4")
                self.assertEqual(video.duracion_segundos, 25)
                self.assertEqual(self.saved_files(), [])

    def test_progress_panel_is_available_in_every_video_upload_form(self):
        self.client.force_login(self.publisher)
        video = Videos.objects.create(nombre="Prueba", descripcion="", visitas=0)
        for url in (
            self.upload_url,
            reverse("video_manager_add"),
            reverse("video_manager_edit", args=[video.pk]),
            reverse("admin:app_videos_change", args=[video.pk]),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, "data-upload-panel", count=1)
                self.assertContains(response, "js/video-upload.js", count=1)
                self.assertContains(response, "css/components/upload-progress.css", count=1)

    def test_admin_progress_does_not_confirm_a_video_deleted_during_edit(self):
        self.client.force_login(self.publisher)
        response = self.post_with_progress(
            reverse("admin:app_videos_change", args=[99999]),
            {"nombre": "Ya no existe", "descripcion": "", "visitas": "0", "_save": "1"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertNotIn("application/json", response["Content-Type"])
        self.assert_no_publication()
