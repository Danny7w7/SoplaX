import json
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Permission
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import (
    Actor, AliasActor, Categoria, DerechosVideo, EstadoRevision, Estudio, HuellaVideo, MarcadorVideo,
    RecursoMetadato, ReferenciaMetadatos, Usuario, Videos,
)


SCENE_ID = "c24e78c5-1495-4405-8a1d-4eb779fb8a23"
ACTOR_ID = "29129772-945a-4c53-bfbc-4ac201bad931"
PHOTO = "https://cdn.example.test/profile.webp"


def scene_response():
    return {"data": {
        "id": SCENE_ID, "_id": 47, "title": "Título externo", "description": "Descripción externa.",
        "duration": 120, "date": "2023-08-06", "rating": 3.5, "url": "https://example.test/scenes/47",
        "performers": [{"name": "Ana A. 1", "parent": {
            "id": ACTOR_ID, "name": "Ana A.", "image": PHOTO, "bio": "Biografía externa.",
            "extras": {"birthday": "1995-01-01", "career_start_year": 2020, "ethnicity": "Omitir"},
        }}],
        "site": {
            "uuid": "a659c50f-3953-4fd7-bbdc-c6077442fc8c", "name": "Estudio de prueba",
            "network": {"uuid": "52933623-ef42-474a-8e38-a25a52289e5e", "name": "Red de prueba"},
            "parent": {"uuid": "52933623-ef42-474a-8e38-a25a52289e5e", "name": "Red de prueba"},
        },
        "tags": [{"id": 3, "name": "Anal"}, {"id": 4, "name": "Pendiente ficticia"}],
        "hashes": [{"type": "OSHASH", "hash": "0123456789abcdef", "duration": 120, "users": [12345]}],
        "markers": [{"id": 3, "title": "Tramo de ejemplo", "start_time": 14, "end_time": 25}],
    }}


class ImportacionMetadatosTests(TestCase):
    def setUp(self):
        self.actor = Actor.objects.create(nombre="AnaA", biografia="Texto local.")
        self.video = Videos.objects.create(nombre="Título local", video="upload/videos/synthetic.mp4", visitas=0)
        self.video.actores.add(self.actor)
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "response.json"
        self.payload = scene_response()

    def run_import(self, *flags, body=None, **options):
        self.path.write_text(json.dumps(self.payload) if body is None else body, encoding="utf-8")
        output = StringIO()
        args = dict(video=self.video.pk, titulo_esperado=self.video.nombre, escena=SCENE_ID, archivo=self.path)
        call_command("importar_theporndb", *flags, stdout=output, **(args | options))
        return output.getvalue()

    def test_only_stages_the_selected_data_and_repeating_does_not_write(self):
        with CaptureQueriesContext(connection) as queries:
            self.run_import("--dry-run")
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
        self.assertFalse(ReferenciaMetadatos.objects.exists())
        self.run_import("--aplicar")

        self.video.refresh_from_db()
        self.actor.refresh_from_db()
        self.assertEqual(self.video.descripcion, "")
        self.assertEqual(self.actor.biografia, "Texto local.")
        self.assertEqual(self.video.nombre, "Título local")
        self.assertEqual(list(self.video.actores.all()), [self.actor])
        self.assertIsNone(self.video.estudio)
        self.assertFalse(Categoria.objects.exists())

        source = ReferenciaMetadatos.objects.get(video=self.video)
        self.assertEqual(source.proveedor, "theporndb")
        self.assertEqual(source.datos["titulo_original"], "Título externo")
        self.assertEqual(source.datos["descripcion_original"], "Descripción externa.")
        profile = ReferenciaMetadatos.objects.get(actor=self.actor)
        self.assertEqual(profile.identificador, ACTOR_ID)
        self.assertEqual(profile.datos["inicio_carrera"], 2020)
        self.assertNotIn("birthday", json.dumps(profile.datos))
        self.assertNotIn("ethnicity", json.dumps(profile.datos))
        self.assertEqual(AliasActor.objects.get().nombre, "Ana A. 1")
        self.assertEqual(Estudio.objects.count(), 2)
        self.assertEqual(ReferenciaMetadatos.objects.filter(tipo="etiqueta", estado="pendiente").count(), 2)
        self.assertEqual(MarcadorVideo.objects.get().estado, EstadoRevision.PENDIENTE)
        self.assertEqual(HuellaVideo.objects.get().valor, "0123456789abcdef")
        self.assertEqual(RecursoMetadato.objects.get().estado, EstadoRevision.PENDIENTE)
        with CaptureQueriesContext(connection) as queries:
            result = self.run_import("--aplicar")
        self.assertIn("Altas: 0. Cambios: 0. Bajas: 0.", result)
        self.assertFalse(any(q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for q in queries))

    def test_external_refresh_preserves_reviewed_marker_and_local_text(self):
        self.run_import("--aplicar")
        marker = MarcadorVideo.objects.get()
        marker.titulo = "Corrección local"
        marker.inicio = 15
        marker.save()
        self.video.descripcion = "Versión editorial."
        self.video.save(update_fields=["descripcion"])
        self.payload["data"]["markers"][0]["start_time"] = 17
        self.payload["data"]["description"] = "Nueva versión de origen."
        self.run_import("--aplicar", "--completar-vacios")
        self.video.refresh_from_db()
        marker.refresh_from_db()
        self.assertEqual(self.video.descripcion, "Versión editorial.")
        self.assertEqual((marker.titulo, marker.inicio), ("Corrección local", 15))
        self.assertEqual(ReferenciaMetadatos.objects.get(video=self.video).datos["marcadores"][0]["inicio"], 17)

    def test_can_bind_another_provider_and_reuse_admin_mapping(self):
        ReferenciaMetadatos.objects.create(tipo="video", proveedor="fuente-local", identificador="42", video=self.video)
        self.run_import("--aplicar")
        label = Categoria.objects.create(nombre="Categoría revisada")
        tag = ReferenciaMetadatos.objects.get(tipo="etiqueta", identificador="4")
        tag.categoria = label
        tag.estado = EstadoRevision.APROBADO
        tag.save()
        self.run_import("--aplicar", "--completar-vacios")
        self.video.refresh_from_db()
        self.assertEqual(self.video.descripcion, "Descripción externa.")
        self.assertEqual(list(self.video.categorias.all()), [label])
        self.assertEqual(self.video.referencias_metadatos.count(), 2)

    def test_ambiguous_alias_and_bad_payload_cannot_change_catalog(self):
        Actor.objects.create(nombre="Ana A")
        with self.assertRaisesMessage(CommandError, "ambiguo"):
            self.run_import("--aplicar")
        with self.assertRaisesMessage(CommandError, "JSON válida"):
            self.run_import("--aplicar", body="{ malformed")
        with self.assertRaisesMessage(CommandError, "título esperado"):
            self.run_import("--aplicar", titulo_esperado="Otro video")
        self.assertFalse(ReferenciaMetadatos.objects.exists())

    def test_rolls_back_on_storage_error(self):
        with patch.object(MarcadorVideo, "save", side_effect=DatabaseError("synthetic")):
            with self.assertRaisesMessage(CommandError, "revirtieron"):
                self.run_import("--aplicar")
        self.assertFalse(Estudio.objects.exists())
        self.assertFalse(ReferenciaMetadatos.objects.exists())

    def test_authenticated_get_and_rate_limit(self):
        with (
            patch("app.theporndb.build_opener") as opener,
            patch("app.theporndb.sleep") as sleep,
            patch.dict("os.environ", {"THEPORNDB_API_TOKEN": "synthetic-token"}),
        ):
            opener.return_value.open.side_effect = [
                HTTPError("https://api.theporndb.net", 429, "synthetic", {"Retry-After": "1"}, BytesIO()),
                BytesIO(json.dumps(self.payload).encode()),
            ]
            output = self.run_import(archivo=None)
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, f"https://api.theporndb.net/scenes/{SCENE_ID}")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), "Bearer synthetic-token")
        self.assertNotIn("synthetic-token", output)
        sleep.assert_called_once_with(1)

    def test_admin_previews_and_confirms_the_same_selection(self):
        operator = Usuario.objects.create_superuser("editor", "editor@example.test", "synthetic-pass")
        self.client.force_login(operator)
        url = reverse("admin:app_referenciametadatos_importar")
        data = {"video": self.video.pk, "titulo": self.video.nombre, "escena": SCENE_ID}
        from .theporndb import parse_scene
        with patch("app.metadata_admin.read_scene", return_value=parse_scene(self.payload, SCENE_ID)):
            preview = self.client.post(url, data)
            self.assertContains(preview, "Plan de cambios")
            self.assertFalse(ReferenciaMetadatos.objects.exists())
            self.assertFalse(LogEntry.objects.exists())
            confirmation = preview.context["approval"]
            stale = self.client.post(url, {**data, "aplicar": "1", "confirmacion": "invalid"})
            self.assertContains(stale, "simulación expiró")
            self.assertFalse(ReferenciaMetadatos.objects.exists())
            applied = self.client.post(url, {**data, "aplicar": "1", "confirmacion": confirmation})
        self.assertRedirects(applied, reverse("admin:app_referenciametadatos_changelist"))
        self.assertTrue(ReferenciaMetadatos.objects.filter(video=self.video).exists())
        self.assertEqual(LogEntry.objects.get().user_id, operator.pk)


@override_settings(DEVELOPMENT=True, SFW_ENABLED=True)
class PublicacionMetadatosTests(TestCase):
    def setUp(self):
        self.actor = Actor.objects.create(nombre="Perfil local")
        self.video = Videos.objects.create(
            nombre="Video local", video="upload/videos/test.mp4", duracion_segundos=60, visitas=0,
        )
        self.video.actores.add(self.actor)

    def test_public_profile_uses_only_approved_native_media(self):
        recurso = RecursoMetadato.objects.create(actor=self.actor, tipo="retrato", url_origen=PHOTO)
        self.assertEqual(self.client.get(self.actor.get_absolute_url()).status_code, 404)
        self.actor.estado = EstadoRevision.APROBADO
        self.actor.save(update_fields=["estado"])
        perfil = self.actor.get_absolute_url()
        self.assertContains(self.client.get(perfil), self.video.nombre)
        self.assertNotContains(self.client.get(perfil), PHOTO)

        recurso.archivo = "upload/metadatos/portrait.webp"
        recurso.estado = EstadoRevision.APROBADO
        recurso.autorizacion = "permiso editorial"
        recurso.save()
        self.assertNotContains(self.client.get(perfil), "portrait.webp")
        self.client.cookies["soplax_sfw"] = "0"
        self.assertContains(self.client.get(perfil), "portrait.webp")
        self.assertNotContains(self.client.get(perfil), PHOTO)

    def test_review_and_withdrawal_control_all_public_video_routes(self):
        rights = DerechosVideo.objects.create(video=self.video)
        self.assertEqual(self.client.get(self.video.get_absolute_url()).status_code, 404)
        self.assertNotContains(self.client.get(reverse("home")), self.video.nombre)
        rights.estado = EstadoRevision.APROBADO
        rights.distribucion = rights.mayoria_edad = rights.consentimiento = True
        rights.referencia_privada = "Expediente interno 1"
        rights.full_clean()
        rights.save()
        self.assertContains(self.client.get(self.video.get_absolute_url()), self.video.nombre)
        rights.estado = EstadoRevision.RETIRADO
        rights.save()
        self.assertEqual(self.client.get(self.video.get_absolute_url()).status_code, 404)
        self.assertNotContains(self.client.get(reverse("sitemap_videos", kwargs={"page": 1})), self.video.get_absolute_url())

    def test_marker_validation_requires_measured_video_and_is_admin_only(self):
        from django.core.exceptions import ValidationError
        marker = MarcadorVideo(video=self.video, titulo="Tramo interno", inicio=50, fin=61, estado=EstadoRevision.APROBADO)
        with self.assertRaises(ValidationError):
            marker.full_clean()
        marker.fin = 60
        marker.full_clean()
        marker.save()
        self.client.cookies["soplax_sfw"] = "0"
        self.assertNotContains(self.client.get(self.video.get_absolute_url()), marker.titulo)
        staff = Usuario.objects.create_user(username="staff", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse("admin:app_marcadorvideo_changelist")).status_code, 403)

    def test_private_evidence_download_checks_permission_and_audits_access(self):
        reader = Usuario.objects.create_user(username="reader", is_staff=True)
        reader.user_permissions.add(Permission.objects.get(codename="view_derechosvideo"))
        reviewer = Usuario.objects.create_superuser("reviewer", "reviewer@example.test", "synthetic-password")
        folder = Path(self.enterContext(TemporaryDirectory()))
        field = DerechosVideo._meta.get_field("evidencia")
        with patch.object(field, "storage", FileSystemStorage(location=folder, base_url="/private-fixture/")):
            rights = DerechosVideo.objects.create(
                video=self.video, evidencia=SimpleUploadedFile("evidence.pdf", b"%PDF-1.4 fake"),
            )
            download = reverse("admin:app_derechosvideo_evidencia", args=[rights.pk])
            self.client.force_login(reader)
            self.assertNotContains(self.client.get(reverse("admin:app_derechosvideo_change", args=[rights.pk])), rights.evidencia.name)
            self.assertEqual(self.client.get(download).status_code, 403)
            self.client.force_login(reviewer)
            response = self.client.get(download)
            self.assertEqual(b"".join(response.streaming_content), b"%PDF-1.4 fake")
            self.assertIn("attachment", response["Content-Disposition"])
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(LogEntry.objects.get().user_id, reviewer.pk)

    def test_merge_is_explicit_and_preserves_editorial_profile(self):
        reviewer = Usuario.objects.create_superuser("reviewer", "reviewer@example.test", "synthetic-password")
        self.client.force_login(reviewer)
        destination = Actor.objects.create(nombre="Perfil original", biografia="Biografía revisada.")
        reference = ReferenciaMetadatos.objects.create(
            actor=self.actor, proveedor="otro-proveedor", tipo="actor", identificador="17",
        )
        url = reverse("admin:app_actor_fusionar", args=[self.actor.pk])
        self.assertEqual(self.client.post(url, {"destino": destination.pk}).status_code, 200)
        reference.refresh_from_db()
        self.assertEqual(reference.actor_id, self.actor.pk)
        response = self.client.post(url, {"destino": destination.pk, "confirmar": "on"})
        self.assertRedirects(response, reverse("admin:app_actor_change", args=[destination.pk]))
        reference.refresh_from_db()
        self.actor.refresh_from_db()
        destination.refresh_from_db()
        self.assertEqual(reference.actor_id, destination.pk)
        self.assertEqual(self.actor.estado, EstadoRevision.RETIRADO)
        self.assertEqual(destination.biografia, "Biografía revisada.")
        self.assertEqual(list(self.video.actores.all()), [destination])
        self.assertTrue(destination.alias_profesionales.filter(nombre="Perfil local").exists())
