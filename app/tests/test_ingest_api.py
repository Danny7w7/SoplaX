import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from ..ingest_models import huella_token_ingesta
from ..models import Actor, CargaIngesta, Categoria, CredencialIngesta, EstadoRevision, Estudio, RecursoMetadato, ReferenciaMetadatos, Usuario, Videos
from ..video_durations import VideoProbe


TOKEN = "a1b2c3d4" * 8
MP4_HEADER = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isommp42"


def png():
    with BytesIO() as output, Image.new("RGB", (32, 48), "purple") as image:
        image.save(output, "PNG")
        return SimpleUploadedFile("imagen.png", output.getvalue(), content_type="image/png")


@override_settings(RATELIMIT_ENABLE=False)
class IngestaAPITests(TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=self.dir))
        self.probe = self.enterContext(patch("app.video_uploads.read_uploaded_video_probe", return_value=VideoProbe(60, False)))
        self.user = Usuario.objects.create_user("ingesta", is_staff=True)
        self.user.user_permissions.add(*Permission.objects.filter(codename__in=(
            "add_videos", "view_videos", "add_marcadorvideo", "view_marcadorvideo", "change_actor", "add_recursometadato",
        )))
        self.credential = CredencialIngesta.objects.create(nombre="Prueba", usuario=self.user, huella=huella_token_ingesta(TOKEN))
        self.client = Client(enforce_csrf_checks=True)
        self.actor = Actor.objects.create(nombre="Intérprete ficticio")
        self.key = str(uuid4())
        self.video_url = reverse("api_video_carga")

    def upload(self, path=None, data=None, *, key=None, **headers):
        return self.client.post(path or self.video_url, data or self.video_data(), **{
            "HTTP_AUTHORIZATION": f"Bearer {TOKEN}", "HTTP_IDEMPOTENCY_KEY": key or self.key, **headers,
        })

    def video_data(self, **changes):
        metadata = {
            "nombre": "Título propio", "descripcion": "Grabación ficticia", "es_premium": False,
            "actores": [self.actor.pk], "fecha_estreno": "2024-05-20", "duracion_original_segundos": 70,
            "marcadores": [{"titulo": "Comienzo", "inicio": 0}, {"titulo": "Créditos", "inicio": 50, "fin": 60}],
            **changes,
        }
        return {"metadatos": json.dumps(metadata), "video": SimpleUploadedFile("origen.mp4", MP4_HEADER), "miniatura": png()}

    def test_video_stays_pending_and_replay_reuses_the_same_record_and_files(self):
        response = self.upload()
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()
        self.assertEqual(data["estado"], "pendiente")
        self.assertFalse(data["repetida"])
        video = Videos.objects.get(pk=data["id"])
        self.assertEqual(video.nombre, "Título propio")
        self.assertFalse(video.es_premium)
        self.assertEqual((video.duracion_segundos, video.duracion_original_segundos), (60, 70))
        self.assertEqual(list(video.actores.all()), [self.actor])
        self.assertEqual(list(video.marcadores.values_list("inicio", "fin")), [(0, None), (50, 60)])
        self.assertFalse(Videos.objects.publicos().exists())
        status = self.client.get(response["Location"], HTTP_AUTHORIZATION=f"Bearer {TOKEN}").json()
        self.assertFalse(status["publicado"])
        self.assertEqual(len(status["marcadores"]), 2)

        replay = self.upload()
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json(), {**data, "repetida": True})
        self.assertEqual(Videos.objects.count(), 1)
        self.assertEqual(CargaIngesta.objects.count(), 1)
        self.assertEqual(LogEntry.objects.filter(user=self.user).count(), 1)
        self.probe.assert_called_once()

    def test_invalid_marker_rejects_the_entire_upload(self):
        response = self.upload(data=self.video_data(marcadores=[{"titulo": "Fuera de rango", "inicio": 10, "fin": 61}]))
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("marcadores-0-fin", response.json()["error"]["campos"])
        self.assertFalse(Videos.objects.exists())
        self.assertFalse(CargaIngesta.objects.exists())
        self.assertFalse(any(self.dir.rglob("*.mp4")))

    def test_jumps_of_lost_content_are_stored_with_the_video(self):
        response = self.upload(data=self.video_data(saltos=[[40.5, 10], [12, 8.25]]))

        self.assertEqual(response.status_code, 201, response.content)
        video = Videos.objects.get(pk=response.json()["id"])
        self.assertEqual(video.saltos, [[12.0, 8.25], [40.5, 10.0]])
        status = self.client.get(response["Location"], HTTP_AUTHORIZATION=f"Bearer {TOKEN}").json()
        self.assertEqual(status["saltos"], [[12.0, 8.25], [40.5, 10.0]])

    def test_invalid_jumps_reject_the_upload(self):
        for saltos in ([[1, 0]], [[-1, 5]], [[1, 2, 3]], [["1", 2]], [[True, 2]], [1, 2], "0:10"):
            with self.subTest(saltos=saltos):
                self.assertEqual(self.upload(data=self.video_data(saltos=saltos), key=str(uuid4())).status_code, 400)
        self.assertFalse(Videos.objects.exists())

    def test_invalid_metadata_cannot_publish_or_bypass_existing_catalog_choices(self):
        self.assertEqual(self.upload(data=self.video_data(estado="aprobado")).status_code, 400)
        self.assertEqual(self.upload(data=self.video_data(actores=[999999])).status_code, 422)
        self.assertFalse(Videos.objects.exists())

    def test_logged_in_session_is_not_an_api_credential_and_revocation_is_immediate(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(self.video_url, self.video_data()).status_code, 401)
        self.credential.activa = False
        self.credential.save(update_fields=("activa",))
        self.assertEqual(self.upload().status_code, 401)
        self.assertFalse(Videos.objects.exists())

    def test_upload_with_markers_requires_marker_permission(self):
        self.user.user_permissions.remove(Permission.objects.get(codename="add_marcadorvideo"))
        self.assertEqual(self.upload().status_code, 403)
        self.assertFalse(Videos.objects.exists())
        self.assertEqual(self.upload(data=self.video_data(marcadores=[])).status_code, 201)

    def test_a_database_failure_discards_files_and_allows_retry(self):
        with (
            patch("app.ingest_api.LogEntry.objects.log_actions", side_effect=DatabaseError("synthetic")),
            self.assertLogs("app.ingest_api", level="ERROR"),
        ):
            response = self.upload()
        self.assertEqual(response.status_code, 503)
        self.assertFalse(Videos.objects.exists())
        self.assertFalse(CargaIngesta.objects.exists())
        self.assertFalse(any(path.is_file() for path in self.dir.rglob("*")))
        self.assertEqual(self.upload().status_code, 201)

    def test_actor_photo_uses_native_storage_and_waits_for_review(self):
        url = reverse("api_actor_foto", args=[self.actor.pk])
        response = self.upload(url, {"archivo": png(), "autorizacion": "Permiso de prueba"})
        self.assertEqual(response.status_code, 201, response.content)
        photo = RecursoMetadato.objects.get(pk=response.json()["id"])
        self.assertEqual((photo.actor, photo.tipo, photo.estado), (self.actor, "retrato", "pendiente"))
        self.assertEqual(photo.autorizacion, "Permiso de prueba")
        with photo.archivo.open("rb") as file, Image.open(file) as image:
            self.assertEqual(image.format, "WEBP")
        self.assertEqual(self.upload(url, {"archivo": png()}).status_code, 200)
        self.assertEqual(self.upload().status_code, 409)
        self.assertEqual(RecursoMetadato.objects.count(), 1)

    def test_actor_photo_completes_imported_portrait_and_can_be_approved(self):
        source = "https://cdn.theporndb.net/performer/aa/poster/perfil.jpg"
        imported = RecursoMetadato.objects.create(actor=self.actor, tipo="retrato", url_origen=source)
        url = reverse("api_actor_foto", args=[self.actor.pk])
        data = {"archivo": png(), "autorizacion": "ThePornDB · perfil", "url_origen": source, "aprobar": "true"}
        self.assertEqual(self.upload(url, data).status_code, 403)

        self.user.user_permissions.add(Permission.objects.get(codename="change_recursometadato"))
        self.user = Usuario.objects.get(pk=self.user.pk)
        missing = self.upload(url, {**data, "archivo": png(), "autorizacion": ""}, key=str(uuid4()))
        self.assertEqual(missing.status_code, 422, missing.content)

        response = self.upload(url, {**data, "archivo": png()}, key=str(uuid4()))
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["id"], imported.pk)
        imported.refresh_from_db()
        self.assertEqual((imported.estado, imported.autorizacion), ("aprobado", "ThePornDB · perfil"))
        self.assertTrue(imported.archivo.name.endswith(".webp"))
        self.assertEqual(RecursoMetadato.objects.count(), 1)
        self.assertEqual(self.upload(url, {**data, "archivo": png(), "url_origen": "http://x"}, key=str(uuid4())).status_code, 400)

    def test_video_detail_lists_actors_with_portrait_and_source(self):
        response = self.upload()
        video_id = response.json()["id"]
        other = Actor.objects.create(nombre="Con retrato")
        Videos.objects.get(pk=video_id).actores.add(other)
        ReferenciaMetadatos.objects.create(
            proveedor="theporndb", tipo="actor", identificador="bcdd0de2-c8af-4236-af87-63924aff899a",
            nombre=self.actor.nombre, actor=self.actor,
        )
        RecursoMetadato.objects.create(
            actor=other, tipo="retrato", archivo="upload/metadatos/r.webp", autorizacion="ok", estado="aprobado",
        )
        detail = self.client.get(response["Location"], HTTP_AUTHORIZATION=f"Bearer {TOKEN}").json()
        self.assertEqual(detail["actores"], [
            {"id": self.actor.pk, "nombre": self.actor.nombre, "estado": "pendiente", "retrato": False,
             "theporndb_id": "bcdd0de2-c8af-4236-af87-63924aff899a"},
            {"id": other.pk, "nombre": "Con retrato", "estado": "pendiente", "retrato": True, "theporndb_id": None},
        ])

    def test_studio_logo_requires_permission_completes_imported_logo_and_keeps_transparency(self):
        studio = Estudio.objects.create(nombre="Estudio ficticio", estado="aprobado")
        source = "https://cdn.theporndb.net/sites/aa/logo/logo.png"
        imported = RecursoMetadato.objects.create(estudio=studio, tipo="logo", url_origen=source)
        url = reverse("api_estudio_logo", args=[studio.pk])
        with BytesIO() as output, Image.new("RGBA", (64, 32), (255, 255, 255, 0)) as image:
            image.save(output, "PNG")
            transparent = output.getvalue()

        def logo():
            return SimpleUploadedFile("logo.png", transparent, content_type="image/png")

        data = {"autorizacion": "ThePornDB · sitio", "url_origen": source, "aprobar": "true"}
        self.assertEqual(self.upload(url, {**data, "archivo": logo()}).status_code, 403)
        self.user.user_permissions.add(*Permission.objects.filter(codename__in=("change_estudio", "change_recursometadato")))
        self.user = Usuario.objects.get(pk=self.user.pk)
        self.assertEqual(self.upload(url, {**data, "archivo": logo(), "tipo": "retrato"}, key=str(uuid4())).status_code, 422)
        self.assertEqual(self.upload(reverse("api_estudio_logo", args=[999999]), {**data, "archivo": logo()}, key=str(uuid4())).status_code, 404)

        response = self.upload(url, {**data, "archivo": logo()}, key=str(uuid4()))
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["id"], imported.pk)
        imported.refresh_from_db()
        self.assertEqual((imported.estado, imported.autorizacion), ("aprobado", "ThePornDB · sitio"))
        with imported.archivo.open("rb") as file, Image.open(file) as image:
            self.assertEqual((image.format, image.mode), ("WEBP", "RGBA"))
        self.assertEqual(RecursoMetadato.objects.count(), 1)

    def test_video_detail_reports_studio_logo_and_source(self):
        response = self.upload()
        video = Videos.objects.get(pk=response.json()["id"])
        headers = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}
        self.assertNotIn("estudio", self.client.get(response["Location"], **headers).json())

        self.user.user_permissions.add(Permission.objects.get(codename="view_estudio"))
        self.assertIsNone(self.client.get(response["Location"], **headers).json()["estudio"])
        studio = Estudio.objects.create(nombre="Estudio ficticio")
        Videos.objects.filter(pk=video.pk).update(estudio=studio)
        ReferenciaMetadatos.objects.create(proveedor="theporndb", tipo="estudio", identificador="sitio-uuid", estudio=studio)
        expected = {"id": studio.pk, "nombre": "Estudio ficticio", "estado": "pendiente", "logo": False, "theporndb_id": "sitio-uuid"}
        self.assertEqual(self.client.get(response["Location"], **headers).json()["estudio"], expected)
        RecursoMetadato.objects.create(
            estudio=studio, tipo="logo", archivo="upload/metadatos/l.webp", autorizacion="ok", estado="aprobado",
        )
        self.assertTrue(self.client.get(response["Location"], **headers).json()["estudio"]["logo"])

    def patch_texts(self, video_id, body, *, token=TOKEN):
        return self.client.patch(
            reverse("api_video_detalle", args=[video_id]), json.dumps(body), content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def test_video_list_returns_texts_cast_and_tags_in_pages(self):
        studio = Estudio.objects.create(nombre="Estudio ficticio", estado=EstadoRevision.APROBADO)
        category = Categoria.objects.create(nombre="Etiqueta")
        self.actor.genero = Actor.Genero.MUJER
        self.actor.save()
        first = Videos.objects.create(nombre="Uno", descripcion="Texto uno", video="a.mp4", visitas=0, estudio=studio)
        first.actores.add(self.actor)
        first.categorias.add(category)
        Videos.objects.create(nombre="Dos", descripcion="Texto dos", video="b.mp4", visitas=0)
        auth = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}
        page = self.client.get(self.video_url, {"por_pagina": 1}, **auth).json()
        self.assertEqual((page["total"], page["siguiente"]), (2, 2))
        self.assertEqual(page["resultados"][0], {
            "id": first.pk, "url": first.get_absolute_url(), "nombre": "Uno", "descripcion": "Texto uno",
            "nombre_es": "", "descripcion_es": "", "textos_originales": None,
            "actores": [{"id": self.actor.pk, "nombre": self.actor.nombre, "genero": "mujer"}],
            "estudio": "Estudio ficticio", "categorias": ["Etiqueta"], "posturas": [],
            "duracion_segundos": None, "fecha_estreno": None,
        })
        self.assertEqual(self.client.get(self.video_url, {"pagina": 2, "por_pagina": 1}, **auth).json()["resultados"][0]["nombre"], "Dos")
        self.assertEqual(self.client.get(self.video_url, {"publicados": "1"}, **auth).json()["total"], 2)

    def test_text_update_keeps_the_original_once_logs_it_and_changes_the_slug(self):
        video = Videos.objects.create(nombre="Original Title", descripcion="Original text", video="a.mp4", visitas=0)
        self.assertEqual(self.patch_texts(video.pk, {"nombre": "Nuevo"}).status_code, 403)
        self.user.user_permissions.add(Permission.objects.get(codename="change_videos"))
        response = self.patch_texts(video.pk, {
            "nombre": " Angela White Night Nurse ", "descripcion": "New text",
            "nombre_es": "Angela White enfermera de noche", "descripcion_es": "Texto nuevo",
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["url"], f"/en/watch/angela-white-night-nurse-{video.pk}/")
        self.assertEqual(response.json()["cambiados"], ["nombre", "descripcion", "nombre_es", "descripcion_es"])
        self.assertEqual(self.patch_texts(video.pk, {"nombre": "Second Rewrite"}).status_code, 200)
        video.refresh_from_db()
        self.assertEqual((video.nombre, video.descripcion_es), ("Second Rewrite", "Texto nuevo"))
        self.assertEqual(video.textos_originales, {"nombre": "Original Title", "descripcion": "Original text"})
        self.assertEqual(LogEntry.objects.filter(user=self.user, object_id=str(video.pk)).count(), 2)
        unchanged = self.patch_texts(video.pk, {"nombre": "Second Rewrite"}).json()
        self.assertEqual(unchanged["cambiados"], [])

    def test_text_update_rejects_invalid_texts_and_unknown_fields(self):
        self.user.user_permissions.add(Permission.objects.get(codename="change_videos"))
        video = Videos.objects.create(nombre="Original", descripcion="Texto", video="a.mp4", visitas=0)
        response = self.patch_texts(video.pk, {"nombre": "  ", "nombre_es": "x" * 101})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(set(response.json()["error"]["campos"]), {"nombre", "nombre_es"})
        self.assertEqual(self.patch_texts(video.pk, {"visitas": 9}).status_code, 400)
        self.assertEqual(self.patch_texts(video.pk + 99, {"nombre": "Otro"}).status_code, 404)
        self.assertEqual(self.patch_texts(video.pk, {"nombre_es": ""}).status_code, 200)
        video.refresh_from_db()
        self.assertEqual((video.nombre, video.textos_originales), ("Original", {}))

    def test_catalog_lookup_excludes_withdrawn_profiles(self):
        Actor.objects.create(nombre="Perfil retirado", estado="retirado")
        url = reverse("api_catalogo", args=["actores"])
        response = self.client.get(url, HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["resultados"], [{"id": self.actor.pk, "nombre": self.actor.nombre}])

    def test_only_superuser_can_register_credentials_and_secret_is_not_listed(self):
        url = reverse("admin:app_credencialingesta_add")
        client = Client()
        client.force_login(self.user)
        admin = Usuario.objects.create_superuser("admin", "admin@example.test", "synthetic-security-password")
        self.assertEqual(client.get(url).status_code, 403)
        client.force_login(admin)
        data = {"nombre": "Automatización", "usuario": self.user.pk, "activa": "on", "token": "0a3f" * 16}
        self.assertEqual(client.post(url, data).status_code, 302)
        credential = CredencialIngesta.objects.get(nombre=data["nombre"])
        self.assertEqual(credential.huella, huella_token_ingesta(data["token"]))
        response = client.get(reverse("admin:app_credencialingesta_change", args=[credential.pk]))
        self.assertNotContains(response, data["token"])
        self.assertNotContains(response, credential.huella)

    def test_theporndb_import_endpoint_enriches_uploaded_video(self):
        uploaded = self.upload(data=self.video_data(actores=[], marcadores=[]))
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        video_id = uploaded.json()["id"]
        url = reverse("api_video_theporndb", args=[video_id])
        scene_id = "64146292-17e5-4eed-bc91-06d77f6a1cbb"
        payload = {
            "escena_id": scene_id,
            "respuesta": {
                "data": {
                    "id": scene_id,
                    "type": "Scene",
                    "title": "An Autumn Walk",
                    "description": "Descripción desde ThePornDB",
                    "date": "2026-11-20",
                    "duration": 60,
                    "site": {"uuid": "11111111-1111-4111-8111-111111111111", "name": "Sample Studio"},
                    "performers": [
                        {"id": "22222222-2222-4222-8222-222222222222", "name": "Sam Rivera"},
                    ],
                    "tags": [{"id": 7, "name": "Outdoor"}],
                    "markers": [{"id": 9, "title": "Intro", "start_time": 0, "end_time": 10}],
                    "hashes": [{"type": "OSHASH", "hash": "0000000000020000", "duration": 60}],
                }
            },
            "completar_vacios": True,
            "aplicar": True,
        }

        # Sin permisos de edición de videos/referencias responde 403.
        denied = self.client.post(
            url, json.dumps(payload), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {TOKEN}",
        )
        self.assertEqual(denied.status_code, 403)

        self.user.user_permissions.add(*Permission.objects.filter(codename__in=("change_videos", "change_referenciametadatos")))
        response = self.client.post(
            url, json.dumps(payload), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {TOKEN}",
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["video_id"], video_id)
        self.assertEqual(body["escena_id"], scene_id)
        self.assertTrue(body["aplicado"])
        self.assertGreater(body["altas"], 0)
        self.assertTrue(ReferenciaMetadatos.objects.filter(proveedor="theporndb", tipo="video", identificador=scene_id).exists())
        self.assertTrue(Estudio.objects.filter(nombre="Sample Studio").exists())
        self.assertTrue(Actor.objects.filter(nombre="Sam Rivera").exists())

        # Reaplicar la misma escena sobre el mismo video es idempotente.
        replay = self.client.post(
            url, json.dumps(payload), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {TOKEN}",
        )
        self.assertEqual(replay.status_code, 200, replay.content)
        self.assertEqual(replay.json()["altas"], 0)

        # Un UUID inválido devuelve 422.
        bad = self.client.post(
            url, json.dumps({**payload, "escena_id": "no-es-uuid"}),
            content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {TOKEN}",
        )
        self.assertEqual(bad.status_code, 422)

    def test_theporndb_import_auto_approve_and_publish(self):
        categoria = Categoria.objects.create(nombre="Anal")
        uploaded = self.upload(data=self.video_data(actores=[], marcadores=[]))
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        video_id = uploaded.json()["id"]
        url = reverse("api_video_theporndb", args=[video_id])
        scene_id = "74146292-17e5-4eed-bc91-06d77f6a1cbb"
        payload = {
            "escena_id": scene_id,
            "respuesta": {
                "data": {
                    "id": scene_id,
                    "type": "Scene",
                    "title": "Auto Published Scene",
                    "description": "Descripción automática",
                    "date": "2026-12-01",
                    "duration": 60,
                    "site": {"uuid": "33333333-3333-4333-8333-333333333333", "name": "Auto Studio"},
                    "performers": [
                        {"id": "44444444-4444-4444-8444-444444444444", "name": "Alex Auto"},
                    ],
                    "tags": [{"id": 88, "name": "Anal"}],
                    "markers": [{"id": 15, "title": "Escena 1", "start_time": 0, "end_time": 20}],
                }
            },
            "completar_vacios": True,
            "aplicar": True,
            "auto_aprobar": True,
            "publicar": True,
            "nombre": "Auto Published Scene - Auto Studio",
            "descripcion": "Descripción actualizada vía API",
        }

        # Sin permiso change_derechosvideo, publicar=True responde 403.
        self.user.user_permissions.add(*Permission.objects.filter(codename__in=("change_videos", "change_referenciametadatos")))
        forbidden = self.client.post(
            url, json.dumps(payload), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {TOKEN}",
        )
        self.assertEqual(forbidden.status_code, 403)

        self.user.user_permissions.add(Permission.objects.get(codename="change_derechosvideo"))
        response = self.client.post(
            url, json.dumps(payload), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {TOKEN}",
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertTrue(body["auto_aprobado"])
        self.assertTrue(body["publicado"])
        self.assertGreater(body["vinculos"], 0)

        video = Videos.objects.select_related("estudio", "derechos").get(pk=video_id)
        self.assertEqual(video.nombre, "Auto Published Scene - Auto Studio")
        self.assertEqual(video.descripcion, "Descripción actualizada vía API")
        self.assertEqual(video.estudio.nombre, "Auto Studio")
        self.assertEqual(video.estudio.estado, EstadoRevision.APROBADO)
        self.assertEqual([actor.nombre for actor in video.actores.all()], ["Alex Auto"])
        self.assertEqual(video.actores.first().estado, EstadoRevision.APROBADO)
        self.assertEqual(list(video.categorias.all()), [categoria])
        self.assertEqual(video.derechos.estado, EstadoRevision.APROBADO)
        self.assertIsNotNone(video.fecha_publicacion)
        self.assertTrue(Videos.objects.publicos().filter(pk=video_id).exists())
        self.assertEqual(video.marcadores.first().estado, EstadoRevision.APROBADO)

    def test_video_thumbnail_update_replaces_cover_as_webp(self):
        uploaded = self.upload(data=self.video_data(actores=[], marcadores=[]))
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        video_id = uploaded.json()["id"]
        video = Videos.objects.get(pk=video_id)
        old_name = video.miniatura.name
        url = reverse("api_video_miniatura", args=[video_id])

        denied = self.client.post(url, {"miniatura": png()}, HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        self.assertEqual(denied.status_code, 403)

        self.user.user_permissions.add(Permission.objects.get(codename="change_videos"))
        response = self.client.post(url, {"miniatura": png()}, HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        self.assertEqual(response.status_code, 200, response.content)
        new_name = response.json()["miniatura"]
        self.assertNotEqual(new_name, old_name)
        video.refresh_from_db()
        self.assertEqual(video.miniatura.name, new_name)
        with video.miniatura.open("rb") as file, Image.open(file) as image:
            self.assertEqual(image.format, "WEBP")

    def test_theporndb_import_creates_new_categories_adds_missing_tags_and_approves_all_markers(self):
        existing_cat = Categoria.objects.create(nombre="Anal")
        uploaded = self.upload(data=self.video_data(actores=[], marcadores=[]))
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        video_id = uploaded.json()["id"]
        video = Videos.objects.get(pk=video_id)
        video.categorias.add(existing_cat)

        url = reverse("api_video_theporndb", args=[video_id])
        scene_id = "6d3ce58f-f789-4151-be1a-9593249b1cc2"
        self.user.user_permissions.add(*Permission.objects.filter(codename__in=("change_videos", "change_referenciametadatos")))

        # Primera importación sin auto_aprobar deja etiquetas y marcadores pendientes.
        initial_payload = {
            "escena_id": scene_id,
            "respuesta": {
                "data": {
                    "id": scene_id,
                    "type": "Scene",
                    "title": "Stolen Panties",
                    "description": "Escena con varios tags y marcadores.",
                    "date": "2026-12-01",
                    "duration": 65,
                    "tags": [
                        {"id": 101, "name": "Anal"},
                        {"id": 102, "name": "Lingerie"},
                        {"id": 103, "name": "Panties"},
                        {"id": 104, "name": "Doggy Style"},
                    ],
                    "markers": [
                        {"id": 501, "title": "Intro", "start_time": 0, "end_time": 12.6},
                        {"id": 502, "primary_tag": {"name": "Climax"}, "seconds": 40.2, "end_seconds": 64},
                        {"title": "Sin ID", "seconds": 20, "end_seconds": 0},
                    ],
                }
            },
            "completar_vacios": True,
            "aplicar": True,
            "auto_aprobar": False,
        }
        first = self.client.post(
            url, json.dumps(initial_payload), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {TOKEN}",
        )
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(sorted(first.json()["etiquetas_pendientes"]), ["Anal", "Doggy Style", "Lingerie", "Panties"])
        self.assertEqual(video.marcadores.filter(estado=EstadoRevision.PENDIENTE).count(), 3)

        # Segunda importación con auto_aprobar=True crea categorías/posturas faltantes, las suma al video y aprueba marcadores.
        second = self.client.post(
            url, json.dumps({**initial_payload, "auto_aprobar": True}),
            content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {TOKEN}",
        )
        self.assertEqual(second.status_code, 200, second.content)
        body = second.json()
        self.assertEqual(body["etiquetas_pendientes"], [])
        self.assertEqual(body["categorias"], 3)
        self.assertEqual(body["posturas"], 1)
        self.assertEqual(body["marcadores"], 3)

        video.refresh_from_db()
        self.assertEqual(set(video.categorias.values_list("nombre", flat=True)), {"Anal", "Lingerie", "Panties"})
        self.assertEqual(set(video.posturas.values_list("nombre", flat=True)), {"Perrito"})
        self.assertEqual(video.marcadores.filter(estado=EstadoRevision.APROBADO).count(), 3)
        climax = video.marcadores.get(titulo="Climax")
        self.assertEqual((climax.inicio, climax.fin), (40, 60))
        no_id = video.marcadores.get(titulo="Sin ID")
        self.assertEqual((no_id.inicio, no_id.fin), (20, None))
