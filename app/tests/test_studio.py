from datetime import timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image
from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Group, Permission
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from ..ingest_models import CredencialIngesta, huella_token_ingesta
from ..models import (
    Actor, AliasActor, Categoria, DerechosVideo, EstadoRevision, Estudio, Idioma, MarcadorVideo,
    Postura, RecursoMetadato, ReproduccionesDiarias, Usuario, Videos,
)


def perms(*codenames):
    return Permission.objects.filter(codename__in=codenames)


class StudioTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Usuario.objects.create_superuser("admin", "admin@example.com", "clave-segura-123")
        cls.staff = Usuario.objects.create_user("staff", "staff@example.com", "clave-segura-123", is_staff=True)
        cls.member = Usuario.objects.create_user("member", "member@example.com", "clave-segura-123")

    def login(self, user):
        self.client.force_login(user)


class StudioAccessTests(StudioTestCase):
    def test_anonymous_users_are_sent_to_login(self):
        response = self.client.get(reverse("studio_dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_accounts_without_panel_access_are_rejected(self):
        self.login(self.member)
        for name, kwargs in (
            ("studio_dashboard", {}),
            ("studio_catalog", {"kind": "categorias"}),
            ("studio_users", {}),
            ("studio_roles", {}),
        ):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(name, kwargs=kwargs)).status_code, 403)

    def test_staff_only_sees_sections_allowed_by_their_permissions(self):
        self.staff.user_permissions.add(*perms("view_categoria"))
        self.login(self.staff)
        dashboard = self.client.get(reverse("studio_dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, reverse("studio_catalog", kwargs={"kind": "categorias"}))
        self.assertNotContains(dashboard, reverse("studio_catalog", kwargs={"kind": "actores"}))
        self.assertNotContains(dashboard, reverse("studio_users"))
        self.assertEqual(self.client.get(reverse("studio_catalog", kwargs={"kind": "categorias"})).status_code, 200)
        self.assertEqual(self.client.get(reverse("studio_catalog", kwargs={"kind": "actores"})).status_code, 403)
        self.assertEqual(self.client.get(reverse("studio_catalog_add", kwargs={"kind": "categorias"})).status_code, 403)
        self.assertEqual(self.client.get(reverse("studio_users")).status_code, 403)
        self.assertEqual(self.client.get(reverse("studio_roles")).status_code, 403)

    def test_unknown_catalog_section_is_not_found(self):
        self.login(self.admin)
        self.assertEqual(self.client.get(reverse("studio_catalog", kwargs={"kind": "otros"})).status_code, 404)

    def test_account_menu_and_video_library_use_the_studio(self):
        self.login(self.admin)
        self.assertContains(self.client.get(reverse("home")), reverse("studio_dashboard"))
        library = self.client.get(reverse("video_manager"))
        self.assertContains(library, "studio-nav")
        self.assertContains(library, 'aria-current="page"')


class StudioCatalogTests(StudioTestCase):
    def setUp(self):
        self.login(self.admin)

    def test_bulk_add_skips_existing_names_without_case_sensitivity(self):
        Categoria.objects.create(nombre="Amateur")
        response = self.client.post(
            reverse("studio_catalog_add", kwargs={"kind": "categorias"}),
            {"nombres": "amateur\n  Pareja   joven \nNueva\nnueva\n\n"},
        )
        self.assertRedirects(response, reverse("studio_catalog", kwargs={"kind": "categorias"}))
        self.assertQuerySetEqual(
            Categoria.objects.values_list("nombre", flat=True), ["Amateur", "Nueva", "Pareja joven"]
        )

    def test_quick_add_creates_a_single_actor(self):
        self.client.post(reverse("studio_catalog_add", kwargs={"kind": "actores"}), {"nombres": "Ana Ruiz"})
        self.assertTrue(Actor.objects.filter(nombre="Ana Ruiz").exists())

    def test_rename_rejects_duplicates(self):
        first = Categoria.objects.create(nombre="Rubias")
        Categoria.objects.create(nombre="Morenas")
        url = reverse("studio_catalog_edit", kwargs={"kind": "categorias", "pk": first.pk})
        self.assertContains(self.client.post(url, {"nombre": "morenas"}), "Ya existe un elemento con este nombre.")
        self.client.post(url, {"nombre": "Rubias naturales"})
        first.refresh_from_db()
        self.assertEqual(first.nombre, "Rubias naturales")

    def test_list_counts_videos_and_supports_search(self):
        category = Categoria.objects.create(nombre="Exterior")
        Categoria.objects.create(nombre="Interior")
        video = Videos.objects.create(nombre="Paseo", descripcion="", visitas=0)
        video.categorias.add(category)
        response = self.client.get(reverse("studio_catalog", kwargs={"kind": "categorias"}), {"q": "exte"})
        self.assertEqual([item.nombre for item in response.context["items"]], ["Exterior"])
        self.assertEqual(response.context["items"][0].total_videos, 1)

    def test_delete_detaches_videos_without_deleting_them(self):
        category = Categoria.objects.create(nombre="Temporal")
        language = Idioma.objects.create(nombre="Español")
        video = Videos.objects.create(nombre="Clip", descripcion="", visitas=0, idioma=language)
        video.categorias.add(category)

        confirm = self.client.get(reverse("studio_catalog_delete", kwargs={"kind": "categorias", "pk": category.pk}))
        self.assertContains(confirm, "Se quitará de 1 video;")
        self.client.post(reverse("studio_catalog_delete", kwargs={"kind": "categorias", "pk": category.pk}))
        self.client.post(reverse("studio_catalog_delete", kwargs={"kind": "idiomas", "pk": language.pk}))

        video.refresh_from_db()
        self.assertFalse(Categoria.objects.exists())
        self.assertIsNone(video.idioma)
        self.assertFalse(video.categorias.exists())

    def test_staff_with_add_permission_can_create_but_not_delete(self):
        self.staff.user_permissions.add(*perms("view_postura", "add_postura"))
        self.login(self.staff)
        self.client.post(reverse("studio_catalog_add", kwargs={"kind": "posturas"}), {"nombres": "De pie"})
        created = Postura.objects.get(nombre="De pie")
        url = reverse("studio_catalog_delete", kwargs={"kind": "posturas", "pk": created.pk})
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertTrue(Postura.objects.filter(pk=created.pk).exists())


class StudioUserTests(StudioTestCase):
    def setUp(self):
        self.login(self.admin)

    def test_staff_cannot_manage_users_even_with_model_permissions(self):
        self.staff.user_permissions.add(*perms("view_usuario", "change_usuario", "add_usuario"))
        self.login(self.staff)
        self.assertEqual(self.client.get(reverse("studio_users")).status_code, 403)
        self.assertEqual(self.client.get(reverse("studio_user_edit", kwargs={"pk": self.member.pk})).status_code, 403)

    def test_superuser_creates_an_account_that_can_sign_in_with_email(self):
        role = Group.objects.create(name="Editores")
        response = self.client.post(reverse("studio_user_add"), {
            "first_name": "Laura",
            "last_name": "Gómez",
            "email": " Laura@Example.com ",
            "password1": "una-clave-muy-segura-2026",
            "password2": "una-clave-muy-segura-2026",
            "is_staff": "on",
            "groups": [role.pk],
        })
        self.assertRedirects(response, reverse("studio_users"))
        account = Usuario.objects.get(email="laura@example.com")
        self.assertTrue(account.is_staff)
        self.assertEqual(list(account.groups.all()), [role])
        self.client.logout()
        login = self.client.post(reverse("login"), {"email": "laura@example.com", "password": "una-clave-muy-segura-2026"})
        self.assertEqual(login.status_code, 302)

    def test_duplicate_email_is_rejected(self):
        response = self.client.post(reverse("studio_user_add"), {
            "first_name": "Otra",
            "last_name": "Cuenta",
            "email": "MEMBER@example.com",
            "password1": "una-clave-muy-segura-2026",
            "password2": "una-clave-muy-segura-2026",
        })
        self.assertContains(response, "Ya existe una cuenta con este correo.")

    def test_superuser_cannot_remove_their_own_access(self):
        self.client.post(reverse("studio_user_edit", kwargs={"pk": self.admin.pk}), {
            "first_name": "Admin",
            "last_name": "",
            "email": "admin@example.com",
        })
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        self.assertTrue(self.admin.is_staff)
        self.assertTrue(self.admin.is_superuser)
        self.assertEqual(self.admin.first_name, "Admin")

    def test_superuser_grants_panel_access_and_deactivates_accounts(self):
        self.client.post(reverse("studio_user_edit", kwargs={"pk": self.member.pk}), {
            "first_name": "",
            "last_name": "",
            "email": "member@example.com",
            "is_staff": "on",
        })
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_staff)
        self.assertFalse(self.member.is_active)

    def test_list_filters_team_members(self):
        response = self.client.get(reverse("studio_users"), {"filtro": "equipo"})
        self.assertEqual({account.username for account in response.context["users"]}, {"admin", "staff"})

    def test_password_change(self):
        url = reverse("studio_user_password", kwargs={"pk": self.member.pk})
        self.client.post(url, {"new_password1": "otra-clave-segura-2026", "new_password2": "otra-clave-segura-2026"})
        self.member.refresh_from_db()
        self.assertTrue(self.member.check_password("otra-clave-segura-2026"))


class StudioRoleTests(StudioTestCase):
    def setUp(self):
        self.login(self.admin)

    def test_create_role_from_permission_matrix(self):
        selected = list(perms("view_videos", "add_videos", "add_categoria").values_list("pk", flat=True))
        response = self.client.post(reverse("studio_role_add"), {"name": "Editor de contenido", "permisos": selected})
        self.assertRedirects(response, reverse("studio_roles"))
        role = Group.objects.get(name="Editor de contenido")
        self.assertEqual(set(role.permissions.values_list("pk", flat=True)), set(selected))

    def test_editing_a_role_keeps_permissions_outside_the_matrix(self):
        role = Group.objects.create(name="Soporte")
        role.permissions.add(*perms("view_usuario", "view_videos"))
        self.client.post(
            reverse("studio_role_edit", kwargs={"pk": role.pk}),
            {"name": "Soporte", "permisos": list(perms("change_actor").values_list("pk", flat=True))},
        )
        self.assertEqual(
            set(role.permissions.values_list("codename", flat=True)), {"view_usuario", "change_actor"}
        )

    def test_permission_outside_the_matrix_cannot_be_granted(self):
        foreign = Permission.objects.get(codename="delete_usuario")
        response = self.client.post(reverse("studio_role_add"), {"name": "Intruso", "permisos": [foreign.pk]})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Group.objects.filter(name="Intruso").exists())

    def test_role_permissions_unlock_studio_sections(self):
        role = Group.objects.create(name="Clasificación")
        role.permissions.add(*perms("view_actor", "add_actor"))
        self.staff.groups.add(role)
        self.login(self.staff)
        self.assertEqual(self.client.get(reverse("studio_catalog", kwargs={"kind": "actores"})).status_code, 200)

    def test_delete_role_keeps_member_accounts(self):
        role = Group.objects.create(name="Temporal")
        self.staff.groups.add(role)
        self.assertContains(self.client.get(reverse("studio_role_delete", kwargs={"pk": role.pk})), "1 persona perderá")
        self.client.post(reverse("studio_role_delete", kwargs={"pk": role.pk}))
        self.assertFalse(Group.objects.filter(pk=role.pk).exists())
        self.assertTrue(Usuario.objects.filter(pk=self.staff.pk).exists())


class StudioDashboardTests(StudioTestCase):
    def test_dashboard_summarizes_the_catalog(self):
        Videos.objects.create(nombre="Popular", descripcion="", visitas=1500)
        nuevo = Videos.objects.create(nombre="Nuevo", descripcion="", visitas=3)
        ReproduccionesDiarias.objects.create(video=nuevo, dia=timezone.now().date(), total=2)
        ReproduccionesDiarias.objects.create(video=nuevo, dia=timezone.now().date() - timedelta(days=30), total=4)
        self.login(self.admin)
        response = self.client.get(reverse("studio_dashboard"))
        self.assertContains(response, "1.503")
        self.assertContains(response, "Aperturas históricas")
        self.assertContains(response, "Reproducciones válidas")
        self.assertEqual([(video.nombre, video.reproducciones) for video in response.context["top_videos"]], [("Nuevo", 2)])
        self.assertEqual(response.context["unclassified_total"], 2)


class StudioEstudiosTests(StudioTestCase):
    def setUp(self):
        self.login(self.admin)

    def test_crud_and_cycle_validation(self):
        create = self.client.post(reverse("studio_studio_add"), {
            "nombre": "Estudio Uno", "nombre_corto": "E1", "estado": EstadoRevision.APROBADO,
        })
        self.assertRedirects(create, reverse("studio_studios"))
        studio = Estudio.objects.get(nombre="Estudio Uno")

        parent = Estudio.objects.create(nombre="Red Principal", estado=EstadoRevision.APROBADO)
        studio.red = parent
        studio.save()
        cycle = self.client.post(reverse("studio_studio_edit", args=[parent.pk]), {
            "nombre": "Red Principal", "estado": EstadoRevision.APROBADO, "red": studio.pk,
        })
        self.assertContains(cycle, "jerarquía sin ciclos")

        delete = self.client.post(reverse("studio_studio_delete", args=[studio.pk]))
        self.assertRedirects(delete, reverse("studio_studios"))
        self.assertFalse(Estudio.objects.filter(pk=studio.pk).exists())

    def test_staff_needs_estudio_permissions(self):
        self.login(self.staff)
        self.assertEqual(self.client.get(reverse("studio_studios")).status_code, 403)
        self.staff.user_permissions.add(*perms("view_estudio"))
        self.assertEqual(self.client.get(reverse("studio_studios")).status_code, 200)
        self.assertEqual(self.client.get(reverse("studio_studio_add")).status_code, 403)


class StudioActorProfileTests(StudioTestCase):
    def setUp(self):
        self.login(self.admin)
        self.actor = Actor.objects.create(nombre="Camila Sol")

    def test_edit_full_profile_and_manage_aliases_in_studio(self):
        url = reverse("studio_actor_profile", args=[self.actor.pk])
        response = self.client.post(url, {
            "nombre": "Camila Sol",
            "estado": EstadoRevision.APROBADO,
            "inicio_carrera": 2021,
            "fin_carrera": 2025,
            "biografia": "Perfil editado desde Studio.",
        })
        self.assertRedirects(response, url)
        self.actor.refresh_from_db()
        self.assertEqual(self.actor.estado, EstadoRevision.APROBADO)
        self.assertEqual(self.actor.biografia, "Perfil editado desde Studio.")

        add_alias = self.client.post(reverse("studio_actor_alias_add", args=[self.actor.pk]), {
            "nombre": "Cami S.", "estado": EstadoRevision.APROBADO,
        })
        self.assertRedirects(add_alias, url)
        alias = AliasActor.objects.get(actor=self.actor)
        self.assertEqual(alias.nombre, "Cami S.")

        del_alias = self.client.post(reverse("studio_actor_alias_delete", args=[self.actor.pk, alias.pk]))
        self.assertRedirects(del_alias, url)
        self.assertFalse(AliasActor.objects.filter(pk=alias.pk).exists())

    def test_bulk_publish_basic_profiles_from_studio(self):
        video = Videos.objects.create(nombre="Escena pública", descripcion="", video="upload/videos/a.mp4", visitas=0)
        video.actores.add(self.actor)
        draft = Actor.objects.create(nombre="Con borrador", biografia="Borrador")
        video.actores.add(draft)

        response = self.client.post(reverse("studio_actors_publish_basic"))
        self.assertRedirects(response, reverse("studio_catalog", kwargs={"kind": "actores"}))
        self.actor.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(self.actor.estado, EstadoRevision.APROBADO)
        self.assertEqual(draft.estado, EstadoRevision.PENDIENTE)


class StudioRightsTests(StudioTestCase):
    def setUp(self):
        self.video = Videos.objects.create(nombre="Clip pendiente", descripcion="Desc", video="upload/videos/clip.mp4", visitas=0)
        self.rights = DerechosVideo.objects.create(video=self.video)

    def test_approving_rights_in_studio_publishes_video(self):
        self.login(self.admin)
        self.assertFalse(Videos.objects.publicos().filter(pk=self.video.pk).exists())
        url = reverse("studio_rights_edit", args=[self.video.pk])
        response = self.client.post(url, {
            "estado": EstadoRevision.APROBADO,
            "distribucion": "on",
            "mayoria_edad": "on",
            "consentimiento": "on",
            "referencia_privada": "EXP-2026-01",
        })
        self.assertRedirects(response, url)
        self.video.refresh_from_db()
        self.assertIsNotNone(self.video.fecha_publicacion)
        self.assertTrue(Videos.objects.publicos().filter(pk=self.video.pk).exists())

    def test_view_only_hides_private_evidence_and_change_perm_downloads_pdf(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        field = DerechosVideo._meta.get_field("evidencia")
        with patch.object(field, "storage", FileSystemStorage(location=folder, base_url="/private-studio/")):
            self.rights.evidencia = SimpleUploadedFile("doc.pdf", b"%PDF-1.4 ok")
            self.rights.referencia_privada = "SECRETO-99"
            self.rights.save()

            self.staff.user_permissions.add(*perms("view_derechosvideo"))
            self.login(self.staff)
            view_resp = self.client.get(reverse("studio_rights_edit", args=[self.video.pk]))
            self.assertEqual(view_resp.status_code, 200)
            self.assertNotContains(view_resp, "SECRETO-99")
            self.assertEqual(self.client.get(reverse("studio_rights_evidence", args=[self.rights.pk])).status_code, 403)

            self.login(self.admin)
            download = self.client.get(reverse("studio_rights_evidence", args=[self.rights.pk]))
            self.assertEqual(download.status_code, 200)
            self.assertEqual(b"".join(download.streaming_content), b"%PDF-1.4 ok")
            self.assertIn("no-store", download["Cache-Control"])
            self.assertTrue(LogEntry.objects.filter(user=self.admin).exists())


class StudioResourcesAndMarkersTests(StudioTestCase):
    def setUp(self):
        self.login(self.admin)
        self.actor = Actor.objects.create(nombre="Elena")
        self.video = Videos.objects.create(
            nombre="Video con duración", descripcion="", video="upload/videos/dur.mp4", duracion_segundos=120, visitas=0,
        )

    @override_settings(DEVELOPMENT=True)
    def test_upload_and_approve_actor_photo_in_studio(self):
        with TemporaryDirectory() as media, self.settings(MEDIA_ROOT=media):
            raw = BytesIO()
            Image.new("RGB", (80, 80), "purple").save(raw, "PNG")
            photo = SimpleUploadedFile("foto.png", raw.getvalue(), content_type="image/png")
            response = self.client.post(reverse("studio_resource_add"), {
                "tipo": RecursoMetadato.Tipo.RETRATO,
                "actor": self.actor.pk,
                "estado": EstadoRevision.APROBADO,
                "autorizacion": "Contrato 12",
                "orden": 0,
                "archivo": photo,
            })
            self.assertRedirects(response, reverse("studio_resources"))
            asset = RecursoMetadato.objects.get(actor=self.actor)
            self.assertEqual(asset.estado, EstadoRevision.APROBADO)
            with asset.archivo.open("rb") as saved, Image.open(saved) as img:
                self.assertEqual(img.format, "WEBP")

    def test_create_approve_and_delete_marker_in_studio(self):
        bad = self.client.post(reverse("studio_marker_add"), {
            "video": self.video.pk, "titulo": "Muy tarde", "inicio": 130, "estado": EstadoRevision.APROBADO,
        })
        self.assertEqual(bad.status_code, 200)
        self.assertFalse(MarcadorVideo.objects.exists())

        ok = self.client.post(reverse("studio_marker_add"), {
            "video": self.video.pk, "titulo": "Inicio", "inicio": 10, "fin": 40, "estado": EstadoRevision.APROBADO,
        })
        self.assertRedirects(ok, reverse("studio_markers"))
        marker = MarcadorVideo.objects.get()
        self.assertEqual(marker.archivo_validado, self.video.video.name)

        deleted = self.client.post(reverse("studio_marker_delete", args=[marker.pk]))
        self.assertRedirects(deleted, reverse("studio_markers"))
        self.assertFalse(MarcadorVideo.objects.exists())


class StudioApiAndAdvancedTests(StudioTestCase):
    def test_api_credentials_are_superuser_only_and_never_expose_secret_after_creation(self):
        self.login(self.staff)
        self.assertEqual(self.client.get(reverse("studio_api_credentials")).status_code, 403)
        self.assertEqual(self.client.get(reverse("studio_api_credential_add")).status_code, 403)

        self.login(self.admin)
        created = self.client.post(reverse("studio_api_credential_add"), {
            "nombre": "Bot de carga", "usuario": self.staff.pk, "generar_token": "on", "activa": "on",
        })
        self.assertEqual(created.status_code, 200)
        token = created.context["token"]
        self.assertEqual(len(token), 64)
        credential = CredencialIngesta.objects.get(nombre="Bot de carga")
        self.assertEqual(credential.huella, huella_token_ingesta(token))

        listing = self.client.get(reverse("studio_api_credentials"))
        self.assertContains(listing, "Bot de carga")
        self.assertNotContains(listing, token)
        self.assertNotContains(listing, credential.huella)

        toggle = self.client.post(reverse("studio_api_credential_toggle", args=[credential.pk]))
        self.assertRedirects(toggle, reverse("studio_api_credentials"))
        credential.refresh_from_db()
        self.assertFalse(credential.activa)

    def test_dashboard_is_clean_and_advanced_hub_hosts_technical_tools(self):
        self.login(self.admin)
        dash = self.client.get(reverse("studio_dashboard"))
        self.assertNotContains(dash, reverse("admin:app_huellavideo_changelist"))
        self.assertNotContains(dash, reverse("admin:app_referenciametadatos_importar"))
        self.assertContains(dash, reverse("studio_advanced"))

        adv = self.client.get(reverse("studio_advanced"))
        self.assertEqual(adv.status_code, 200)
        self.assertContains(adv, reverse("admin:app_referenciametadatos_importar"))
        self.assertContains(adv, reverse("admin:app_huellavideo_changelist"))
        self.assertContains(adv, reverse("admin:index"))

    def test_video_manager_filters_and_studio_rights_links(self):
        pub = Videos.objects.create(nombre="Video listo", descripcion="", video="upload/videos/ok.mp4", visitas=0)
        pend = Videos.objects.create(nombre="Video nuevo", descripcion="", video="upload/videos/new.mp4", visitas=0)
        DerechosVideo.objects.create(video=pend)
        self.login(self.admin)

        only_pending = self.client.get(reverse("video_manager"), {"filtro": "pendientes"})
        self.assertContains(only_pending, pend.nombre)
        self.assertNotContains(only_pending, pub.nombre)
        self.assertContains(only_pending, reverse("studio_rights_edit", args=[pend.pk]))

        edit_page = self.client.get(reverse("video_manager_edit", args=[pend.pk]))
        self.assertContains(edit_page, reverse("studio_rights_edit", args=[pend.pk]))
        self.assertContains(edit_page, reverse("studio_markers"))
        self.assertContains(edit_page, reverse("studio_resources"))

    def test_seo_tabs_highlight_current_section_and_history_has_kind_filters(self):
        self.login(self.admin)
        settings_page = self.client.get(reverse("studio_seo_settings"))
        self.assertContains(settings_page, f'href="{reverse("studio_seo_settings")}" aria-current="page"')
        html = settings_page.content.decode()
        self.assertLess(html.index("language_code"), html.index("Redes sociales e imagen de marca"))

        history_page = self.client.get(reverse("studio_seo_history"))
        self.assertContains(history_page, f'href="{reverse("studio_seo_history")}" aria-current="page"')
        self.assertContains(history_page, "Personalizaciones")
