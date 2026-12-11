from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from ..category_covers import (
    category_aliases, category_cover_urls, frame_command, generate_video_cover_frames, marker_frame_seconds,
    marker_keys, video_cover_plan,
)
from ..models import Categoria, EstadoRevision, MarcadorVideo, PortadaCategoria, Usuario, Videos


WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00/\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07\x00"


class FramePlanningTests(SimpleTestCase):
    def test_marker_frames_spread_over_the_interval_and_respect_duration(self):
        self.assertEqual(marker_frame_seconds(100, 200, 600), [125, 150, 175])
        # Sin final se toma un tramo corto; cerca del final del video se recorta y se evitan repetidos.
        self.assertEqual(marker_frame_seconds(100, None, 600), [105, 110, 115])
        self.assertEqual(marker_frame_seconds(598, None, 600), [598])
        self.assertEqual(marker_frame_seconds(600, None, 600), [])
        self.assertEqual(marker_frame_seconds(10, 12, None), [10])

    def test_aliases_and_keys_ignore_case_spaces_and_accents(self):
        self.assertEqual(category_aliases(" Missionary,doggystyle , ,MISSIONARY, Cowgirl "), ["Missionary", "doggystyle", "Cowgirl"])
        category = Categoria(nombre="Standing Doggy Style", alias_marcadores="Doggystyle, Prone Bone")
        self.assertEqual(marker_keys(category), {"standingdoggystyle", "doggystyle", "pronebone"})
        self.assertEqual(marker_keys(Categoria(nombre="Trío")), {"trio"})

    def test_frame_command_is_single_threaded_and_low_priority(self):
        with patch("app.category_covers.shutil.which", return_value="/usr/bin/tool"):
            command = frame_command("https://cdn.example/v.mp4", 40, "/tmp/out/40.png", remote=True)
        self.assertEqual(command[:5], ["nice", "-n", "19", "ionice", "-c"])
        self.assertEqual(command.count("-i"), 1)
        self.assertEqual(command[command.index("-ss") + 1], "40")
        self.assertLess(command.index("-threads"), command.index("-i"))
        self.assertEqual(command.count("-threads"), 2)
        self.assertIn("https,tls,tcp", command)
        self.assertEqual(command[-1], "/tmp/out/40.png")
        with patch("app.category_covers.shutil.which", return_value=None):
            self.assertEqual(frame_command("/v.mp4", 1, "/o.png")[0], "ffmpeg")


class CoverStorageTestCase(TestCase):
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

    def create_video(self, name, **fields):
        return Videos.objects.create(**{
            "nombre": name,
            "descripcion": "Descripción",
            "miniatura": f"upload/Miniaturas/Premium/{name.lower().replace(' ', '-')}.webp",
            "video": self.storage.save("upload/videos/video.mp4", ContentFile(b"mp4")),
            "duracion_segundos": 600,
            "visitas": 0,
            **fields,
        })

    def approved_marker(self, video, title, start, end=None):
        return MarcadorVideo.objects.create(
            video=video, titulo=title, inicio=start, fin=end,
            estado=EstadoRevision.APROBADO, archivo_validado=video.video.name,
        )

    def frame(self, video, *, marker=None, category=None, second=10, **fields):
        cover = PortadaCategoria.objects.create(
            origen=PortadaCategoria.Origen.MARCADOR if marker else PortadaCategoria.Origen.MANUAL,
            video=video, marcador=marker, categoria=category, segundo=second,
            archivo_video=video.video.name, **fields,
        )
        cover.imagen = self.storage.save(f"upload/portadas-categorias/{cover.pk}.webp", ContentFile(WEBP))
        cover.save(update_fields=["imagen"])
        return cover


def fake_frames(get_source, seconds, *, remote=False):
    get_source()
    for second in seconds:
        yield second, WEBP


def fake_ffmpeg(failing=()):
    """Simula FFmpeg: escribe un PNG en la ruta de salida o falla en los segundos indicados."""
    from subprocess import CalledProcessError

    from PIL import Image

    def run(command, **kwargs):
        second = int(command[command.index("-ss") + 1])
        if second in failing:
            raise CalledProcessError(1, command)
        Image.new("RGB", (32, 18), "purple").save(command[-1], "PNG")

    return run


class GenerationTests(CoverStorageTestCase):
    @patch("app.category_covers.extract_frames", side_effect=fake_frames)
    def test_generation_creates_marker_and_manual_frames_once(self, extract):
        video = self.create_video("Scene One")
        marker = self.approved_marker(video, "Anal", 100, 200)
        MarcadorVideo.objects.create(video=video, titulo="Pending", inicio=300, estado=EstadoRevision.PENDIENTE)
        category = Categoria.objects.create(nombre="Big Tits")
        manual = PortadaCategoria.objects.create(
            origen=PortadaCategoria.Origen.MANUAL, categoria=category, video=video, segundo=42,
        )

        self.assertEqual(video_cover_plan(video.pk), (3, 1))
        self.assertEqual(generate_video_cover_frames(video.pk), 4)
        extract.assert_called_once()
        self.assertEqual(extract.call_args.args[1], [42, 125, 150, 175])
        self.assertEqual(
            sorted(PortadaCategoria.objects.filter(marcador=marker).values_list("segundo", flat=True)), [125, 150, 175],
        )
        manual.refresh_from_db()
        self.assertTrue(self.storage.exists(manual.imagen.name))
        self.assertEqual(manual.archivo_video, video.video.name)

        extract.reset_mock()
        self.assertEqual(video_cover_plan(video.pk), (0, 0))
        self.assertEqual(generate_video_cover_frames(video.pk), 0)
        extract.assert_not_called()

    @patch("app.category_covers.extract_frames", side_effect=fake_frames)
    def test_replaced_video_regenerates_frames_but_keeps_discarded_ones_out(self, extract):
        video = self.create_video("Scene Two")
        marker = self.approved_marker(video, "Riding", 10, 30)
        kept = self.frame(video, marker=marker, second=15)
        dropped = self.frame(video, marker=marker, second=20, descartada=True)
        old_image = kept.imagen.name
        Videos.objects.filter(pk=video.pk).update(video="upload/videos/new.mp4")
        MarcadorVideo.objects.filter(pk=marker.pk).update(archivo_validado="upload/videos/new.mp4")
        self.storage.save("upload/videos/new.mp4", ContentFile(b"mp4"))

        generate_video_cover_frames(video.pk)
        kept.refresh_from_db()
        dropped.refresh_from_db()
        self.assertEqual(kept.archivo_video, "upload/videos/new.mp4")
        self.assertNotEqual(kept.imagen.name, old_image)
        self.assertFalse(self.storage.exists(old_image))
        self.assertNotIn(20, extract.call_args.args[1])

    def test_deleting_a_frame_removes_its_file(self):
        video = self.create_video("Scene Three")
        cover = self.frame(video, category=Categoria.objects.create(nombre="POV"))
        name = cover.imagen.name
        with self.captureOnCommitCallbacks(execute=True):
            cover.delete()
        self.assertFalse(self.storage.exists(name))

    def test_marker_approval_queues_frames_only_outside_development(self):
        video = self.create_video("Scene Four")
        with patch("app.category_covers._run_or_enqueue") as run, self.captureOnCommitCallbacks(execute=True):
            self.approved_marker(video, "Blowjob", 5, 50)
        run.assert_not_called()
        with override_settings(DEVELOPMENT=False):
            with patch("app.category_covers._run_or_enqueue") as run, self.captureOnCommitCallbacks(execute=True):
                self.approved_marker(video, "Facial", 60, 90)
                MarcadorVideo.objects.create(video=video, titulo="Kissing", inicio=1)
            run.assert_called_once_with(video.pk)

    @override_settings(DEVELOPMENT=False)
    def test_production_enqueues_on_the_preview_queue(self):
        from ..category_covers import _run_or_enqueue

        with patch("django_rq.get_queue") as get_queue:
            _run_or_enqueue(7)
        get_queue.assert_called_once_with("video_previews", commit_mode="auto")
        self.assertEqual(get_queue.return_value.enqueue.call_args.args[1:], (7,))

    @patch("app.category_covers.extract_frames", side_effect=fake_frames)
    def test_command_simulates_by_default_and_applies_on_request(self, extract):
        video = self.create_video("Scene Five")
        self.approved_marker(video, "Missionary", 100, 160)
        out = StringIO()
        call_command("generar_portadas_categorias", stdout=out)
        self.assertIn(f"Video {video.pk}: 3 fotogramas nuevos y 0 por regenerar.", out.getvalue())
        self.assertIn("Simulación: 3 fotogramas por extraer", out.getvalue())
        self.assertFalse(PortadaCategoria.objects.exists())
        extract.assert_not_called()

        out = StringIO()
        call_command("generar_portadas_categorias", "--aplicar", stdout=out)
        self.assertIn("Aplicado: 3 fotogramas guardados de 3 planeados", out.getvalue())
        self.assertEqual(PortadaCategoria.objects.exclude(imagen="").count(), 3)

    @patch("app.category_covers.subprocess.run", side_effect=fake_ffmpeg(failing={130}))
    def test_partial_runs_keep_saved_frames_and_interrupts_end_cleanly(self, run):
        from django.core.management.base import CommandError

        video = self.create_video("Scene Six")
        self.approved_marker(video, "Riding", 100, 160)
        out = StringIO()
        with self.assertLogs("app.category_covers", "WARNING"):
            call_command("generar_portadas_categorias", "--aplicar", stdout=out)
        self.assertIn("2 fotogramas guardados de 3 planeados. Los faltantes quedan pendientes", out.getvalue())
        self.assertEqual(video_cover_plan(video.pk), (0, 1))

        run.side_effect = KeyboardInterrupt
        with self.assertRaisesMessage(CommandError, "Interrumpido. Los fotogramas ya guardados se conservan"):
            call_command("generar_portadas_categorias", "--aplicar", stdout=StringIO())


class ExtractionFailureTests(SimpleTestCase):
    def test_a_failing_frame_is_skipped_and_the_rest_are_extracted(self):
        from ..category_covers import extract_frames

        sources = []
        with patch("app.category_covers.subprocess.run", side_effect=fake_ffmpeg(failing={20})), \
                self.assertLogs("app.category_covers", "WARNING"):
            frames = dict(extract_frames(lambda: sources.append(1) or "/v.mp4", [10, 20, 30]))
        self.assertEqual(sorted(frames), [10, 30])
        self.assertTrue(all(content.startswith(b"RIFF") for content in frames.values()))
        self.assertEqual(len(sources), 3)

    def test_a_broken_source_stops_after_three_consecutive_failures(self):
        from ..category_covers import CategoryCoverError, extract_frames

        run = fake_ffmpeg(failing={1, 2, 3, 4, 5})
        with patch("app.category_covers.subprocess.run", side_effect=run) as mocked, \
                self.assertLogs("app.category_covers", "WARNING"), \
                self.assertRaisesMessage(CategoryCoverError, "No se pudieron extraer"):
            list(extract_frames(lambda: "/v.mp4", [1, 2, 3, 4, 5]))
        self.assertEqual(mocked.call_count, 3)


class SelectionTests(CoverStorageTestCase):
    def test_frames_from_markers_aliases_and_studio_beat_thumbnails_without_repeats(self):
        anal_video = self.create_video("Anal Scene")
        mixed_video = self.create_video("Mixed Scene")
        hidden_video = self.create_video("Hidden Scene", video="")
        anal = Categoria.objects.create(nombre="Anal")
        hardcore = Categoria.objects.create(nombre="Hardcore", alias_marcadores="Missionary, Doggystyle")
        milf = Categoria.objects.create(nombre="MILF")
        blonde = Categoria.objects.create(nombre="Blonde")
        for video in (anal_video, mixed_video):
            video.categorias.add(anal, hardcore, milf, blonde)

        anal_frames = {self.frame(anal_video, marker=self.approved_marker(anal_video, "anal", 50), second=s).imagen.name for s in (55, 60)}
        doggy = self.frame(mixed_video, marker=self.approved_marker(mixed_video, "Doggy Style", 100), second=105)
        self.frame(mixed_video, marker=self.approved_marker(mixed_video, "Missionary", 200), second=205, descartada=True)
        stale = self.frame(mixed_video, marker=self.approved_marker(mixed_video, "Doggystyle", 300), second=305)
        PortadaCategoria.objects.filter(pk=stale.pk).update(archivo_video="upload/videos/old.mp4")
        hidden_marker = MarcadorVideo.objects.create(video=hidden_video, titulo="Anal", inicio=1, estado=EstadoRevision.APROBADO)
        hidden = self.frame(hidden_video, marker=hidden_marker, second=2)
        manual = self.frame(mixed_video, category=milf, second=33)

        for day in range(1, 15):
            with self.subTest(day=day), patch("app.category_covers.timezone.localdate", return_value=date(2026, 12, day)):
                urls = category_cover_urls([anal, hardcore, milf, blonde])
            self.assertEqual(set(urls), {anal.pk, hardcore.pk, milf.pk, blonde.pk})
            self.assertEqual(len(set(urls.values())), 4)
            self.assertIn(urls[anal.pk].removeprefix("/media/"), anal_frames)
            self.assertEqual(urls[hardcore.pk], f"/media/{doggy.imagen.name}")
            self.assertEqual(urls[milf.pk], f"/media/{manual.imagen.name}")
            self.assertIn("Miniaturas", urls[blonde.pk])
            self.assertNotIn(hidden.imagen.name, urls[anal.pk])

    def test_directory_renders_frame_covers(self):
        video = self.create_video("Directory Scene")
        other = self.create_video("Second Scene")
        category = Categoria.objects.create(nombre="Facial")
        video.categorias.add(category)
        other.categorias.add(category)
        cover = self.frame(video, marker=self.approved_marker(video, "Facial", 10), second=12)
        with override_settings(SFW_ENABLED=False, ACCESS_GATE_ENABLED=False, ADS_ENABLED=False):
            response = self.client.get(reverse("categories_index"))
        self.assertContains(response, f'<img src="/media/{cover.imagen.name}" alt=""')


@override_settings(SFW_ENABLED=False)
class StudioCoverTests(CoverStorageTestCase):
    def setUp(self):
        super().setUp()
        self.admin = Usuario.objects.create_superuser("covers-admin", "covers@example.com", "long-test-password")
        self.client.force_login(self.admin)
        self.category = Categoria.objects.create(nombre="Anal", slug="anal-hd", descripcion="Texto SEO.")
        self.video = self.create_video("Studio Scene")
        self.video.categorias.add(self.category)
        self.edit_url = reverse("studio_catalog_edit", kwargs={"kind": "categorias", "pk": self.category.pk})

    def test_edit_page_lists_covers_and_keeps_slug_description_and_aliases(self):
        marker = self.approved_marker(self.video, "Anal", 10, 40)
        cover = self.frame(self.video, marker=marker, second=17)
        response = self.client.get(self.edit_url)
        self.assertContains(response, 'id="portadas"')
        self.assertContains(response, cover.imagen.url)
        self.assertContains(response, 'value="anal-hd"')
        self.assertContains(response, "Texto SEO.")
        self.assertContains(response, '<option value="Anal">')
        self.assertContains(response, f'<option value="{self.video.pk}">Studio Scene · 10:00</option>', html=True)

        response = self.client.post(self.edit_url, {
            "nombre": "Anal", "slug": "anal-hd", "descripcion": "Texto SEO.",
            "alias_marcadores": "Anal Doggy Style, anal doggystyle , Ass To Mouth",
        })
        self.assertRedirects(response, reverse("studio_catalog", kwargs={"kind": "categorias"}))
        self.category.refresh_from_db()
        self.assertEqual(self.category.alias_marcadores, "Anal Doggy Style, Ass To Mouth")
        self.assertEqual(self.category.descripcion, "Texto SEO.")
        self.assertEqual(self.category.slug, "anal-hd")

    def test_add_manual_cover_validates_time_and_queues_generation(self):
        add_url = reverse("studio_category_cover_add", kwargs={"pk": self.category.pk})
        with patch("app.studio.queue_video_cover_frames") as queue:
            response = self.client.post(add_url, {"video": self.video.pk, "momento": "8:34"})
        self.assertRedirects(response, f"{self.edit_url}#portadas")
        cover = PortadaCategoria.objects.get()
        self.assertEqual((cover.origen, cover.categoria, cover.segundo), ("manual", self.category, 514))
        queue.assert_called_once_with(self.video.pk)

        for momento in ("10:00", "1:75", "abc"):
            with self.subTest(momento=momento), patch("app.studio.queue_video_cover_frames"):
                response = self.client.post(add_url, {"video": self.video.pk, "momento": momento})
                self.assertEqual(response.status_code, 400)
        outsider = self.create_video("Outside Scene")
        response = self.client.post(add_url, {"video": outsider.pk, "momento": "1:00"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(PortadaCategoria.objects.count(), 1)

    def test_toggle_discards_and_restores(self):
        cover = self.frame(self.video, category=self.category, second=30)
        toggle = reverse("studio_category_cover_toggle", kwargs={"pk": cover.pk})
        response = self.client.post(toggle, {"categoria": self.category.pk})
        self.assertRedirects(response, f"{self.edit_url}#portadas")
        cover.refresh_from_db()
        self.assertTrue(cover.descartada)
        with patch("app.studio.queue_video_cover_frames"):
            self.client.post(toggle, {"categoria": self.category.pk})
        cover.refresh_from_db()
        self.assertFalse(cover.descartada)

    def test_cover_actions_require_change_permission(self):
        staff = Usuario.objects.create_user("viewer", "viewer@example.com", "long-test-password", is_staff=True)
        self.client.force_login(staff)
        cover = self.frame(self.video, category=self.category, second=30)
        add_url = reverse("studio_category_cover_add", kwargs={"pk": self.category.pk})
        self.assertEqual(self.client.post(add_url, {"video": self.video.pk, "momento": "1:00"}).status_code, 403)
        toggle = reverse("studio_category_cover_toggle", kwargs={"pk": cover.pk})
        self.assertEqual(self.client.post(toggle, {"categoria": self.category.pk}).status_code, 403)
