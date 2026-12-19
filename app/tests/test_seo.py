from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils.translation import override
from redis.exceptions import ConnectionError as RedisConnectionError

from ..models import SEOChangeLog, SEOOverride, SEOSettings, SEOTemplate, Usuario, Videos
from ..seo.forms import OverrideForm, SettingsForm, TemplateForm
from ..seo.metadata import SEOContext, invalidate, load_bundle, resolve
from ..seo.operations import restore_entry, restore_inheritance, save_record
from ..seo.reports import diagnostics, video_context
from ..seo.rules import PageType, substitute, validate_pattern, validate_social_image


class HeadParser(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)
    def handle_starttag(self, tag, attrs):
        if tag in {"meta", "link", "title", "html", "script"}:
            self.tags.append((tag, dict(attrs)))
    def matching(self, tag, key, value):
        return [attrs for name, attrs in self.tags if name == tag and attrs.get(key) == value]


@override_settings(PUBLIC_BASE_URL="https://soplax.example", HOME_ADS={}, PLAY_ADS={},
                   PREROLL_VAST_URL="", PAUSE_AD_VAST_URL="", POPUNDER_ENABLED=False,
                   ACCESS_GATE_ENABLED=False, DEVTOOLS_GUARD_ENABLED=False)
class SEOTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Usuario.objects.create_superuser("seo-admin", "seo-admin@example.com", "long-test-password")
        cls.staff = Usuario.objects.create_user("seo-staff", "seo-staff@example.com", "long-test-password", is_staff=True)
        cls.video = Videos.objects.create(nombre="Un título de contenido", descripcion="Descripción real del contenido.", video="qa/video.mp4", visitas=0)

    def setUp(self):
        cache.clear()

    def grant(self, *names):
        self.staff.user_permissions.add(*Permission.objects.filter(content_type__app_label="app", codename__in=names))
        self.client.force_login(self.staff)

    def save(self, instance, **data):
        return save_record(instance, data, actor=self.admin, expected_revision=instance.revision)


class ResolutionTests(SEOTestCase):
    def test_defaults_work_without_configuration_or_templates(self):
        result = resolve(video_context(self.video), video=self.video)
        self.assertEqual(result.title, f"{self.video.nombre} · SoplaX")
        self.assertEqual(result.description, self.video.descripcion)
        self.assertEqual(result.origins["title"], "default")
        self.assertIn("soplax-logo.webp", result.social_image)
        self.assertFalse(SEOSettings.objects.exists())

    def test_per_field_priority_override_template_global_default(self):
        self.save(SEOSettings(), title="Global", description="Global description", title_template="", description_template="")
        self.save(SEOTemplate(name="Videos", page_type=PageType.VIDEO), active=True, title="{{titulo}} con {{marca}}")
        custom = self.save(SEOOverride(video=self.video), title="Título individual")
        result = resolve(video_context(self.video), video=self.video, override=custom)
        self.assertEqual(result.title, "Título individual")
        self.assertEqual(result.description, "Global description")
        self.assertEqual(result.origins["title"], "custom")
        self.assertEqual(result.origins["description"], "global")
        custom = self.save(custom, title="")
        result = resolve(video_context(self.video), override=custom)
        self.assertEqual(result.origins["title"], "template")
        self.assertEqual(result.title, self.video.nombre + " con SoplaX")

    def test_inactive_overrides_and_templates_inherit(self):
        self.save(SEOTemplate(name="Inactiva", page_type=PageType.VIDEO), title="No mostrar")
        item = self.save(SEOOverride(video=self.video), active=False, title="No mostrar")
        self.assertNotIn("No mostrar", resolve(video_context(self.video), override=item).title)

    def test_social_fields_inherit_individually_and_brand_image_never_uses_video_assets(self):
        item = self.save(SEOOverride(video=self.video), og_title="Social independiente")
        metadata = resolve(video_context(self.video), override=item)
        self.assertEqual(metadata.og_title, "Social independiente")
        self.assertEqual(metadata.twitter_title, metadata.title)
        self.assertEqual(metadata.og_description, metadata.description)
        self.assertNotIn("qa/", metadata.social_image)

    def test_empty_values_and_source_html_are_safe(self):
        context = SEOContext(PageType.VIDEO, "<script>alert(1)</script> & título", "")
        result = resolve(context, override={})
        self.assertNotIn("<script>", result.title)
        self.assertTrue(result.description)
        self.assertEqual(substitute("{{titulo}} {{separador}} {{marca}} {{separador}}", {"titulo": "", "marca": "SoplaX", "separador": "·"}), "SoplaX")
        self.assertEqual(substitute("{{titulo}} - {{marca}}", {"titulo": "", "marca": "SoplaX"}), "SoplaX")
        self.assertEqual(substitute("{{titulo}} {{separador}} {{marca}}", {"titulo": "Video ·", "marca": "SoplaX", "separador": "·"}), "Video · SoplaX")

    def test_language_inherits_django_and_can_use_a_supported_language(self):
        self.save(SEOSettings(), language_code="es")
        self.assertEqual(resolve(video_context(self.video)).language, "es")


class ValidationTests(SEOTestCase):
    def test_templates_only_accept_context_variables_and_not_expressions(self):
        for value in ("{{no_existe}}", "{{titulo|safe}}", "{% include 'x' %}", "{{__class__}}", "<script>x</script>"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                validate_pattern(value, PageType.VIDEO)
        with self.assertRaises(ValidationError):
            validate_pattern("Página {{numero_pagina}}", PageType.VIDEO)
        validate_pattern("Página {{numero_pagina}}", PageType.PAGINATED)

    def test_unknown_variables_are_form_errors(self):
        form = TemplateForm({"name": "Videos", "page_type": "video", "title": "{{url_secreta}}", "revision": 0})
        self.assertFalse(form.is_valid())
        self.assertIn("title", form.errors)

    def test_html_scripts_signed_urls_and_credentials_are_rejected(self):
        for value in ("<img onerror=alert(1)>", "javascript:alert(1)", "https://example.com/?X-Amz-Signature=secret", "password=secret"):
            form = OverrideForm({"title": value, "active": "on", "revision": 0}, instance=SEOOverride(video=self.video))
            self.assertFalse(form.is_valid(), value)

    def test_social_image_requires_first_party_unsigned_image_and_approval(self):
        for url in ("https://evil.example/ad.jpg", "https://soplax.example/static/images/x.png?token=secret", "https://soplax.example/media/upload/thumb.jpg"):
            with self.assertRaises(ValidationError):
                validate_social_image(url)
        with self.assertRaises(ValidationError):
            self.save(SEOOverride(video=self.video), social_image="https://soplax.example/static/images/soplax-logo.webp")

    def test_database_guarantees_one_settings_row_and_one_active_template_per_type(self):
        SEOSettings.objects.create()
        with self.assertRaises(IntegrityError), transaction.atomic():
            SEOSettings.objects.bulk_create([SEOSettings(pk=2)])
        SEOTemplate.objects.create(name="Uno", page_type="video", active=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SEOTemplate.objects.bulk_create([SEOTemplate(name="Dos", page_type="video", active=True)])

    def test_override_target_integrity_and_video_cascade(self):
        item = SEOOverride.objects.create(video=self.video)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SEOOverride.objects.bulk_create([SEOOverride(video=self.video)])
        with self.assertRaises(IntegrityError), transaction.atomic():
            SEOOverride.objects.bulk_create([SEOOverride()])
        self.video.delete()
        self.assertFalse(SEOOverride.objects.filter(pk=item.pk).exists())


class AuditAndCacheTests(SEOTestCase):
    def test_writes_are_audited_noops_are_not_and_stale_writes_fail(self):
        item = self.save(SEOOverride(video=self.video), title="Primera versión")
        self.assertEqual(SEOChangeLog.objects.count(), 1)
        same = self.save(item, title="Primera versión")
        self.assertEqual(same.revision, item.revision)
        self.assertEqual(SEOChangeLog.objects.count(), 1)
        with self.assertRaises(ValidationError):
            save_record(item, {"title": "No guardar"}, actor=self.admin, expected_revision=0)
        self.assertEqual(SEOOverride.objects.get(pk=item.pk).title, "Primera versión")

    def test_restore_is_a_new_audit_event(self):
        item = self.save(SEOOverride(video=self.video), title="Antes")
        entry = SEOChangeLog.objects.latest("pk")
        item = self.save(item, title="Después")
        restored = restore_entry(entry, actor=self.admin, expected_revision=item.revision)
        self.assertEqual(restored.title, "Antes")
        self.assertEqual(SEOChangeLog.objects.latest("pk").operation, "restore")

    def test_restoring_current_version_still_records_the_explicit_restoration(self):
        item = self.save(SEOOverride(video=self.video), title="Versión actual")
        entry = SEOChangeLog.objects.latest("pk")
        restored = restore_entry(entry, actor=self.admin, expected_revision=item.revision)
        self.assertEqual(restored.revision, item.revision + 1)
        self.assertEqual(SEOChangeLog.objects.latest("pk").operation, "restore")

    def test_bulk_rollback_and_success_preserve_notes(self):
        one = self.save(SEOOverride(video=self.video), title="Uno", notes="Observación administrativa")
        two = self.save(SEOOverride(page_key="home"), title="Dos")
        count = SEOChangeLog.objects.count()
        with self.assertRaises(ValidationError):
            restore_inheritance([one.pk, two.pk], {str(one.pk): one.revision, str(two.pk): 99}, actor=self.admin)
        self.assertEqual(SEOChangeLog.objects.count(), count)
        restore_inheritance([one.pk, two.pk], {str(one.pk): one.revision, str(two.pk): two.revision}, actor=self.admin)
        one.refresh_from_db()
        self.assertFalse(one.active)
        self.assertEqual(one.notes, "Observación administrativa")
        self.assertEqual(SEOChangeLog.objects.count(), count + 2)

    def test_cache_cold_three_queries_warm_zero_and_commit_invalidates(self):
        with patch("app.seo.metadata.connection", SimpleNamespace(in_atomic_block=False)):
            with self.assertNumQueries(3):
                load_bundle()
            with self.assertNumQueries(0):
                load_bundle()
            with self.captureOnCommitCallbacks(execute=True):
                self.save(SEOSettings(), brand="Marca actualizada")
            self.assertEqual(load_bundle()["settings"]["brand"], "Marca actualizada")

    def test_redis_outage_falls_back_to_database(self):
        with patch("app.seo.metadata.cache.get_or_set", side_effect=RedisConnectionError):
            self.assertEqual(resolve(SEOContext(PageType.HOME)).title, "SoplaX · Premium Porn Videos Completely Free in HD")

    def test_public_catalog_has_seven_cold_queries_and_retains_two_warm_queries(self):
        # En frío, 2 consultas más para los enlaces a categorías y actores; se guardan en caché.
        with patch("app.seo.metadata.connection", SimpleNamespace(in_atomic_block=False)):
            with self.assertNumQueries(7):
                self.client.get(reverse("home"))
            with self.assertNumQueries(2):
                self.client.get(reverse("home"))

    def test_diagnostics_find_real_duplicates_and_use_bounded_queries(self):
        from ..seo.rules import PAGE_REGISTRY
        Videos.objects.bulk_create([Videos(nombre="Título repetido", descripcion="Texto repetido", video="qa.mp4", visitas=0) for _ in range(35)])
        with self.assertNumQueries(4):
            report = diagnostics()
        self.assertEqual(report["total"], 36 + len(PAGE_REGISTRY))
        self.assertGreaterEqual(len(report["duplicate_title"]), 35)


class StudioSEOTests(SEOTestCase):
    def test_anonymous_and_nonprivileged_staff_cannot_use_module(self):
        self.assertEqual(self.client.get(reverse("studio_seo_dashboard")).status_code, 302)
        self.client.force_login(self.staff)
        for route in ("studio_seo_dashboard", "studio_seo_settings", "studio_seo_templates", "studio_seo_records", "studio_seo_history"):
            self.assertEqual(self.client.get(reverse(route)).status_code, 403)

    def test_readonly_role_has_navigation_but_cannot_write_or_preview(self):
        self.grant("view_seo")
        self.assertContains(self.client.get(reverse("studio_dashboard")), "SEO y metadatos")
        self.assertEqual(self.client.get(reverse("studio_seo_settings")).status_code, 200)
        self.assertEqual(self.client.post(reverse("studio_seo_settings"), {}).status_code, 403)
        self.assertEqual(self.client.post(reverse("studio_seo_preview"), {"mode": "settings"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("studio_seo_export")).status_code, 403)

    def test_all_studio_screens_render_and_records_paginate_in_database(self):
        self.client.force_login(self.admin)
        Videos.objects.bulk_create([Videos(nombre=f"Video {i}", descripcion="Descripción", video="qa.mp4", visitas=0) for i in range(28)])
        for route in ("studio_seo_dashboard", "studio_seo_settings", "studio_seo_templates", "studio_seo_template_add", "studio_seo_records", "studio_seo_history"):
            self.assertEqual(self.client.get(reverse(route)).status_code, 200, route)
        response = self.client.get(reverse("studio_seo_records"), {"page": 2})
        self.assertEqual(len(response.context["rows"]), 4)
        self.assertEqual(response.context["page"].paginator.count, 29)

    def test_preview_does_not_save_and_csrf_is_required(self):
        self.client.force_login(self.admin)
        data = {"mode": "override", "entity": "video", "key": self.video.pk, "title": "Vista previa A & B", "revision": 0, "active": "on"}
        response = self.client.post(reverse("studio_seo_preview"), data)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["values"]["title"], "Vista previa A & B")
        self.assertFalse(SEOOverride.objects.exists())
        self.assertFalse(SEOChangeLog.objects.exists())
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.post(reverse("studio_seo_preview"), data).status_code, 403)
        for key in ("not-an-id", "²", "9" * 100, "-1"):
            with self.subTest(key=key):
                self.assertEqual(self.client.post(reverse("studio_seo_preview"), {**data, "key": key}).status_code, 404)

    def test_override_save_and_bulk_explicit_confirmation(self):
        self.client.force_login(self.admin)
        url = reverse("studio_seo_override", kwargs={"entity": "video", "key": self.video.pk})
        self.assertEqual(self.client.post(url, {"title": "Personalizado", "active": "on", "revision": 0}).status_code, 302)
        item = SEOOverride.objects.get(video=self.video)
        response = self.client.post(reverse("studio_seo_bulk"), {"selected": [item.pk]})
        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        self.assertTrue(item.active)
        token = response.context["confirmation"]
        self.client.post(reverse("studio_seo_bulk"), {"confirmation": token, "confirmed": "yes"})
        item.refresh_from_db()
        self.assertFalse(item.active)

    def test_export_escapes_spreadsheet_formula_prefixes(self):
        self.client.force_login(self.admin)
        self.save(SEOOverride(video=self.video), title="=1+1")
        response = self.client.get(reverse("studio_seo_export"))
        content = "".join(chunk.decode() if isinstance(chunk, bytes) else chunk for chunk in response.streaming_content)
        self.assertIn("'=1+1", content)

    def test_video_editor_exposes_seo_only_with_separate_permission(self):
        self.grant("change_videos")
        url = reverse("video_manager_edit", args=[self.video.pk])
        self.assertNotContains(self.client.get(url), 'name="seo-title"')
        self.assertEqual(self.client.post(url, {"seo-title": "No permitido"}).status_code, 403)
        self.staff.user_permissions.add(*Permission.objects.filter(codename__in=["view_seo", "personalize_seo"]))
        self.assertContains(self.client.get(url), 'name="seo-title"')

    def test_inline_video_editor_saves_video_and_seo_atomically(self):
        self.client.force_login(self.admin)
        url = reverse("video_manager_edit", args=[self.video.pk])
        data = {"nombre": "Nombre editado", "descripcion": "Descripción editada", "es_premium": "on",
                "seo-title": "Título SEO", "seo-active": "on", "seo-revision": 0}
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302, response.content)
        self.video.refresh_from_db()
        self.assertEqual(self.video.nombre, "Nombre editado")
        item = SEOOverride.objects.get(video=self.video)
        self.assertEqual(item.title, "Título SEO")
        data.update({"nombre": "No guardar", "seo-title": "Conflicto"})
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)
        self.video.refresh_from_db()
        self.assertEqual(self.video.nombre, "Nombre editado")
        self.assertEqual(SEOOverride.objects.get(pk=item.pk).title, "Título SEO")

    def test_inline_ajax_validation_returns_prefixed_seo_errors_without_saving_video(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("video_manager_edit", args=[self.video.pk]), {
            "nombre": "No guardar", "descripcion": "Descripción", "es_premium": "on",
            "seo-title": "<script>alert(1)</script>", "seo-revision": 0, "seo-active": "on",
        }, HTTP_X_REQUESTED_WITH="XMLHttpRequest", HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 422)
        self.assertIn("seo-title", response.json()["errors"])
        self.video.refresh_from_db()
        self.assertEqual(self.video.nombre, "Un título de contenido")

    def test_template_duplicate_toggle_and_defaults_confirmation(self):
        self.client.force_login(self.admin)
        item = self.save(SEOTemplate(name="Personalizada", page_type="video"), title="Título fijo")
        action = lambda name: reverse("studio_seo_template_action", args=[item.pk, name])
        self.client.post(action("duplicate"), {"revision": item.revision})
        self.assertEqual(SEOTemplate.objects.count(), 2)
        self.assertFalse(SEOTemplate.objects.exclude(pk=item.pk).get().active)
        response = self.client.post(action("defaults"), {"revision": item.revision})
        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.title, "Título fijo")
        self.client.post(action("defaults"), {"revision": item.revision, "confirmed": "yes"})
        item.refresh_from_db()
        self.assertIn("{{titulo}}", item.title)
        self.client.post(action("activate"), {"revision": item.revision})
        item.refresh_from_db()
        self.assertTrue(item.active)
        self.client.post(action("deactivate"), {"revision": item.revision})
        item.refresh_from_db()
        self.assertFalse(item.active)

    def test_history_restoration_requires_both_restore_and_target_capability(self):
        item = self.save(SEOSettings(), brand="Marca revisada")
        log = SEOChangeLog.objects.latest("pk")
        self.grant("view_seo", "view_seo_history", "restore_seo")
        url = reverse("studio_seo_restore", args=[log.pk])
        self.assertEqual(self.client.post(url, {"confirmed": "yes", "revision": item.revision}).status_code, 403)

    def test_bulk_rejects_changed_selection_without_partial_changes(self):
        self.client.force_login(self.admin)
        item = self.save(SEOOverride(video=self.video), title="Antes")
        response = self.client.post(reverse("studio_seo_bulk"), {"selected": item.pk})
        token = response.context["confirmation"]
        self.save(item, title="Edición concurrente")
        self.client.post(reverse("studio_seo_bulk"), {"confirmation": token, "confirmed": "yes"})
        self.assertEqual(SEOOverride.objects.get(pk=item.pk).title, "Edición concurrente")

    def test_new_permissions_can_be_assigned_in_existing_role_form(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("studio_role_add"))
        self.assertContains(page, "Restaurar versiones SEO")
        permission = Permission.objects.get(content_type__app_label="app", codename="configure_seo")
        self.client.post(reverse("studio_role_add"), {"name": "Editores SEO", "permisos": [permission.pk]})
        from django.contrib.auth.models import Group
        self.assertTrue(Group.objects.get(name="Editores SEO").permissions.filter(pk=permission.pk).exists())


class RetentionTests(SEOTestCase):
    def test_retention_is_readonly_by_default_and_does_not_touch_active_metadata(self):
        from datetime import timedelta
        from io import StringIO
        from django.core.management import call_command
        from django.utils import timezone
        item = self.save(SEOSettings(), brand="Conservar")
        log = SEOChangeLog.objects.latest("pk")
        SEOChangeLog.objects.filter(pk=log.pk).update(created_at=timezone.now() - timedelta(days=400))
        call_command("limpiar_historial_seo", stdout=StringIO())
        self.assertTrue(SEOChangeLog.objects.filter(pk=log.pk).exists())
        call_command("limpiar_historial_seo", aplicar=True, usuario=self.admin.pk, stdout=StringIO())
        self.assertFalse(SEOChangeLog.objects.filter(pk=log.pk).exists())
        self.assertEqual(SEOSettings.objects.get().brand, "Conservar")


class PublicHTMLTests(SEOTestCase):
    def test_html_has_exactly_one_metadata_tag_and_existing_canonical_and_adult_rating(self):
        self.save(SEOOverride(video=self.video), title='A title with "quotes" & symbols')
        url = self.video.get_absolute_url()
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        head = HeadParser(html)
        self.assertEqual(len([tag for tag, _ in head.tags if tag == "title"]), 1)
        self.assertEqual(len(head.matching("meta", "name", "description")), 1)
        self.assertEqual(head.matching("meta", "name", "rating"), [{"name": "rating", "content": "adult"}])
        self.assertEqual(head.matching("meta", "name", "RATING"), [{"name": "RATING", "content": "RTA-5042-1996-1400-1577-RTA"}])
        self.assertEqual(head.matching("link", "rel", "canonical"), [{"rel": "canonical", "href": "https://soplax.example" + url}])
        self.assertEqual(len(head.matching("meta", "property", "og:title")), 1)
        self.assertEqual(head.matching("meta", "property", "og:type"), [{"property": "og:type", "content": "video.other"}])
        self.assertEqual(head.matching("meta", "property", "og:site_name"), [{"property": "og:site_name", "content": "SoplaX"}])
        self.assertEqual(len(head.matching("meta", "name", "twitter:title")), 1)
        self.assertIn("&quot;quotes&quot; &amp; symbols", html)
        self.assertIn('type="application/ld+json"', html)
        self.assertIn('"@type":"VideoObject"', html)
        self.assertIn('"isFamilyFriendly":false', html)
        self.assertIn('"@type":"BreadcrumbList"', html)

    def test_search_remains_noindex_without_canonical_and_pagination_keeps_self_canonical(self):
        head = HeadParser(self.client.get(reverse("home"), {"search": "título"}).content.decode())
        self.assertEqual(head.matching("meta", "name", "robots")[0]["content"], "noindex, follow")
        self.assertEqual(head.matching("link", "rel", "canonical"), [])
        Videos.objects.bulk_create([Videos(nombre=f"Paginación {i}", descripcion="", video="qa.mp4", visitas=0) for i in range(26)])
        head = HeadParser(self.client.get(reverse("home"), {"page": 2}).content.decode())
        self.assertEqual(head.matching("link", "rel", "canonical")[0]["href"], "https://soplax.example/en/?page=2")
        self.assertEqual(head.matching("meta", "name", "robots"), [])

    def test_visitor_search_input_is_not_copied_into_metadata(self):
        response = self.client.get(reverse("home"), {"search": "persona@example.test"})
        head = response.content.decode().split("</head>", 1)[0]
        self.assertNotIn("persona@example.test", head)
        self.assertIn("Search results", head)

    def test_legacy_video_redirect_and_privacy_canonical_use_localized_urls(self):
        redirect = self.client.get(f"/play/{self.video.pk}/")
        self.assertEqual(redirect.status_code, 301)
        self.assertEqual(redirect["Location"], self.video.get_absolute_url())
        privacy = self.client.get(reverse("privacy"))
        self.assertEqual(HeadParser(privacy.content.decode()).matching("link", "rel", "canonical"), [
            {"rel": "canonical", "href": "https://soplax.example/en/privacy/"},
        ])

    def test_metadata_never_enables_google_or_changes_age_verification(self):
        self.save(SEOSettings(), og_title="Marca social")
        response = self.client.get(reverse("home"))
        self.assertContains(response, 'id="age-gate"')
        self.assertNotContains(response, "gtm.js?id=")
        self.assertNotIn("unsafe-eval", response["Content-Security-Policy"])

    def test_home_and_actor_emit_english_locales_structured_data_and_panel_noindex(self):
        from ..models import Actor, AliasActor, EstadoRevision

        home = self.client.get("/en/")
        html = home.content.decode()
        head = HeadParser(html)
        self.assertEqual(head.matching("meta", "property", "og:locale"), [{"property": "og:locale", "content": "en_US"}])
        self.assertIn({"property": "og:locale:alternate", "content": "en_GB"}, head.matching("meta", "property", "og:locale:alternate"))
        self.assertIn('"@type":"WebSite"', html)
        self.assertIn('"@type":"SearchAction"', html)
        self.assertIn('"@type":"Organization"', html)
        self.assertIn("Premium Porn Videos Completely Free in HD", html)

        actor = Actor.objects.create(nombre="Jane Star", biografia="Featured performer.", estado=EstadoRevision.APROBADO)
        AliasActor.objects.create(actor=actor, nombre="J. Star", estado=EstadoRevision.APROBADO)
        actor_response = self.client.get(actor.get_absolute_url())
        actor_html = actor_response.content.decode()
        actor_head = HeadParser(actor_html)
        self.assertEqual(actor_head.matching("meta", "property", "og:type"), [{"property": "og:type", "content": "profile"}])
        self.assertIn('"@type":"Person"', actor_html)
        self.assertIn('"alternateName":["J. Star"]', actor_html)
        self.assertIn('"@type":"BreadcrumbList"', actor_html)

        for route in ("login", "register", "recover", "redirect"):
            with self.subTest(route=route):
                panel = self.client.get(reverse(route))
                panel_head = HeadParser(panel.content.decode())
                self.assertEqual(panel_head.matching("meta", "name", "robots"), [{"name": "robots", "content": "noindex, nofollow"}])

    @override_settings(PUBLIC_THUMBNAIL_BASE_URL="https://thumbs.soplax.example")
    def test_public_thumbnail_origin_populates_video_schema_without_signed_urls(self):
        video = Videos.objects.create(
            nombre="Scene </script> Test",
            descripcion="Clean description.",
            video="qa/scene.mp4",
            miniatura="upload/Miniaturas/Premium/scene.webp",
            duracion_segundos=754,
            visitas=42,
        )
        response = self.client.get(video.get_absolute_url())
        html = response.content.decode()
        self.assertIn('"thumbnailUrl":["https://thumbs.soplax.example/upload/Miniaturas/Premium/scene.webp"]', html)
        self.assertIn('"duration":"PT12M34S"', html)
        self.assertNotIn("Scene </script> Test", html)

    @override_settings(INDEXNOW_KEY="abcdef1234567890")
    def test_indexnow_key_verification_and_dry_run_command(self):
        from io import StringIO
        from django.core.management import call_command

        ok = self.client.get("/abcdef1234567890.txt")
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.content.decode(), "abcdef1234567890")
        self.assertEqual(self.client.get("/wrong-key-999999.txt").status_code, 404)

        out = StringIO()
        call_command("enviar_indexnow", "--dry-run", "--idioma=en", stdout=out)
        output = out.getvalue()
        self.assertIn("[DRY-RUN]", output)
        self.assertIn("https://soplax.example/abcdef1234567890.txt", output)
        self.assertIn("https://soplax.example/en/", output)

    @override_settings(
        PUBLIC_BASE_URL="https://soplax.example", SEO_CATEGORY_MIN_INDEXABLE_VIDEOS=1,
        SEO_HUB_MIN_INDEXABLE_VIDEOS=1, SEO_HUB_MIN_VIDEOS_CON_TEXTO=1,
    )
    def test_indexnow_window_lists_only_what_changed(self):
        from datetime import timedelta
        from django.utils import timezone
        from ..models import Actor, Categoria, EstadoRevision, Estudio
        from ..seo.indexnow import collect_public_urls

        now = timezone.now()
        old_category = Categoria.objects.create(nombre="Old Niche")
        new_category = Categoria.objects.create(nombre="Fresh Niche")
        old_studio = Estudio.objects.create(nombre="Old Studio", estado=EstadoRevision.APROBADO)
        new_studio = Estudio.objects.create(nombre="Fresh Studio", estado=EstadoRevision.APROBADO)
        old = Videos.objects.create(nombre="Old Clip", video="old.mp4", visitas=0, estudio=old_studio)
        old.categorias.add(old_category)
        fresh = Videos.objects.create(nombre="Fresh Clip", video="fresh.mp4", visitas=0, estudio=new_studio)
        fresh.categorias.add(new_category)
        Videos.objects.filter(pk=old.pk).update(fecha_publicacion=now - timedelta(days=5))
        Videos.objects.filter(pk=fresh.pk).update(fecha_publicacion=now - timedelta(hours=2))
        actor = Actor.objects.create(nombre="Old Performer", estado=EstadoRevision.APROBADO)
        old.actores.add(actor)
        Actor.objects.filter(pk=actor.pk).update(actualizado_en=now - timedelta(days=5))

        with override("en"):
            fresh_url = f"https://soplax.example{fresh.get_absolute_url()}"
            old_url = f"https://soplax.example{old.get_absolute_url()}"
            new_category_url = f"https://soplax.example{new_category.get_absolute_url()}"
            old_category_url = f"https://soplax.example{old_category.get_absolute_url()}"
            new_studio_url = f"https://soplax.example{new_studio.get_absolute_url()}"
            old_studio_url = f"https://soplax.example{old_studio.get_absolute_url()}"
            actor_url = f"https://soplax.example{actor.get_absolute_url()}"

        urls = collect_public_urls(languages=["en"], since=now - timedelta(hours=24))
        self.assertIn("https://soplax.example/en/", urls)
        self.assertNotIn("https://soplax.example/en/privacy/", urls)
        for url in (fresh_url, new_category_url, new_studio_url):
            self.assertIn(url, urls)
        for url in (old_url, old_category_url, old_studio_url, actor_url):
            self.assertNotIn(url, urls)

        self.assertEqual(collect_public_urls(languages=["en"], since=now - timedelta(minutes=30)), [])
        everything = collect_public_urls(languages=["en"])
        for url in (old_url, old_category_url, old_studio_url, actor_url, "https://soplax.example/en/privacy/"):
            self.assertIn(url, everything)

    @override_settings(INDEXNOW_KEY="abcdef1234567890")
    def test_indexnow_command_reports_a_rejected_batch(self):
        from io import BytesIO, StringIO
        from urllib.error import HTTPError
        from django.core.management import call_command
        from django.core.management.base import CommandError

        rejected = HTTPError("https://api.indexnow.org/indexnow", 403, "Forbidden", {}, BytesIO(b"Key not valid"))
        with patch("app.management.commands.enviar_indexnow.submit_batch", side_effect=rejected):
            with self.assertRaisesMessage(CommandError, "HTTP 403 Key not valid"):
                call_command("enviar_indexnow", "--enviar", "--idioma=en", stdout=StringIO())

    @override_settings(ACCESS_GATE_ENABLED=True, GOOGLE_TAG_MANAGER_ID="GTM-TEST123")
    def test_modals_use_data_nosnippet_and_home_renders_localized_editorial_intro(self):
        home_en = self.client.get("/en/")
        html_en = home_en.content.decode()
        self.assertIn('<div class="age-gate__panel" data-nosnippet>', html_en)
        self.assertIn('data-cookie-consent data-nosnippet', html_en)
        self.assertIn('<div class="access-check__panel" data-nosnippet>', html_en)
        self.assertIn('class="home-intro container"', html_en)
        self.assertIn("Premium porn videos, completely free in HD", html_en)
        self.assertIn('href="/en/categories/"', html_en)
        self.assertIn('href="/en/actors/"', html_en)
        self.assertIn('href="/en/studios/"', html_en)

        home_es = self.client.get("/es/")
        html_es = home_es.content.decode()
        self.assertIn("Videos Porno Premium Completamente Gratis en HD", html_es)
        self.assertIn("Videos porno premium, completamente gratis en HD", html_es)
        self.assertIn("Mira videos porno premium completos y gratis en SoplaX", html_es)
        self.assertIn('href="/es/categorias/"', html_es)

        search = self.client.get("/en/", {"search": "título"})
        self.assertNotContains(search, 'class="home-intro container"')

    def test_video_without_description_generates_unique_fallback_summary(self):
        from ..models import Actor, Categoria, EstadoRevision, Estudio

        studio = Estudio.objects.create(nombre="Prime Studio", estado=EstadoRevision.APROBADO)
        actor = Actor.objects.create(nombre="Khloe Star", estado=EstadoRevision.APROBADO)
        category = Categoria.objects.create(nombre="POV")
        video = Videos.objects.create(
            nombre="Khloe Star Full Scene",
            descripcion="",
            video="qa/no-desc.mp4",
            estudio=studio,
            visitas=5,
        )
        video.actores.add(actor)
        video.categorias.add(category)

        en_response = self.client.get(f"/en/watch/khloe-star-full-scene-{video.pk}/")
        en_html = en_response.content.decode()
        expected_en = "Watch Khloe Star Full Scene starring Khloe Star from Prime Studio completely free in HD on SoplaX. Full scene in POV."
        self.assertIn(f'name="description" content="{expected_en}"', en_html)
        self.assertIn(f'<p class="watch__text" id="video-description">{expected_en}</p>', en_html)
        self.assertIn(f'"description":"{expected_en}"', en_html)
        self.assertIn('<div class="age-gate__panel" data-nosnippet>', en_html)

        es_response = self.client.get(f"/es/watch/khloe-star-full-scene-{video.pk}/")
        es_html = es_response.content.decode()
        expected_es = "Mira Khloe Star Full Scene con Khloe Star de Prime Studio completamente gratis en HD en SoplaX. Escena completa en POV."
        self.assertIn(f'name="description" content="{expected_es}"', es_html)
        self.assertIn(f'<p class="watch__text" id="video-description">{expected_es}</p>', es_html)

    def test_long_video_description_and_actor_bio_are_cleanly_trimmed_for_meta_tags(self):
        from ..models import Actor, EstadoRevision

        long_video_desc = (
            "Competition for class president heats up in this full HD scene with non-stop action from start to finish. "
            "Later the rivals team up for a wild finale that keeps the cameras rolling. "
            "Estudio: Work Me Harder | Intérpretes: Gem Jewels, Khloe Kapri | Estreno: 2023-08-06 | Etiquetas: Anal, POV"
        )
        video = Videos.objects.create(nombre="Long Meta Clip", descripcion=long_video_desc, video="qa/long.mp4", visitas=1)
        video_resp = self.client.get(video.get_absolute_url())
        video_html = video_resp.content.decode()
        video_desc_meta = HeadParser(video_html).matching("meta", "name", "description")[0]["content"]
        self.assertLessEqual(len(video_desc_meta), 158)
        self.assertNotIn("Estudio:", video_desc_meta)
        self.assertNotIn("Intérpretes:", video_desc_meta)
        self.assertTrue(video_desc_meta.endswith("."))
        # Full description stays visible in the page body.
        self.assertIn("wild finale", video_html)

        long_bio = (
            "Khloe Star is a petite blonde performer known for high-energy scenes across top studios worldwide. "
            + ("She has starred in dozens of acclaimed full-length HD releases over the past decade. " * 25)
        )
        actor = Actor.objects.create(nombre="Khloe Star", biografia=long_bio, estado=EstadoRevision.APROBADO)
        actor_resp = self.client.get(actor.get_absolute_url())
        actor_html = actor_resp.content.decode()
        actor_head = HeadParser(actor_html)
        actor_desc_meta = actor_head.matching("meta", "name", "description")[0]["content"]
        self.assertLessEqual(len(actor_desc_meta), 158)
        self.assertIn("<title>Khloe Star Free HD Porn Videos · SoplaX</title>", actor_html)
        self.assertIn("dozens of acclaimed", actor_html)
