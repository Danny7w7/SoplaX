from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.translation import override

from ..models import Actor, Categoria, EstadoRevision, Estudio, Postura, SEOOverride, SEOSettings, SEOTemplate, Usuario, Videos
from ..seo.operations import save_record
from ..seo.rules import PageType
from .test_helpers import AnalyticsConsentMixin
from .test_seo import HeadParser


@override_settings(
    PUBLIC_BASE_URL="https://soplax.example",
    SFW_ENABLED=False,
    ADS_ENABLED=False,
    ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False,
    GOOGLE_TAG_MANAGER_ENABLED=False,
    HOME_ADS={},
    PLAY_ADS={},
    PREROLL_VAST_URL="",
    PAUSE_AD_VAST_URL="",
    POPUNDER_ENABLED=False,
    # Estas pruebas cubren el umbral histórico de 2 videos; el umbral común de 3 está en test_indexacion_hubs.
    SEO_HUB_MIN_INDEXABLE_VIDEOS=2,
    SEO_HUB_MIN_VIDEOS_CON_TEXTO=2,
)
class SEOPhase2HubTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Usuario.objects.create_superuser("hub-admin", "hub-admin@example.com", "long-test-password")
        cls.network = Estudio.objects.create(nombre="Obsidian Network", descripcion="Flagship network.", estado=EstadoRevision.APROBADO)
        cls.studio = Estudio.objects.create(
            nombre="Velvet Studios", descripcion="Curated studio scenes.", red=cls.network, estado=EstadoRevision.APROBADO,
        )
        cls.pending_studio = Estudio.objects.create(nombre="Pending Studio", estado=EstadoRevision.PENDIENTE)
        cls.actor = Actor.objects.create(
            nombre="Elena Cross", biografia="Award-winning performer.", genero=Actor.Genero.MUJER, estado=EstadoRevision.APROBADO,
        )
        cls.pending_actor = Actor.objects.create(nombre="Pending Actor", estado=EstadoRevision.PENDIENTE)
        cls.cat_pov = Categoria.objects.create(nombre="POV", descripcion="First-person HD scenes.")
        cls.cat_thin = Categoria.objects.create(nombre="Single Tag")
        cls.cat_empty = Categoria.objects.create(nombre="Empty Niche")
        cls.pos_rich = Postura.objects.create(nombre="Doggy Style")
        cls.pos_thin = Postura.objects.create(nombre="Rare Position")

        cls.v1 = Videos.objects.create(
            nombre="First Scene", descripcion="Opening scene description.", video="qa/v1.mp4", visitas=10, estudio=cls.studio,
        )
        cls.v2 = Videos.objects.create(
            nombre="Second Scene", descripcion="Most watched scene.", video="qa/v2.mp4", visitas=500, estudio=cls.studio,
        )
        cls.v1.categorias.add(cls.cat_pov, cls.cat_thin)
        cls.v2.categorias.add(cls.cat_pov)
        cls.v1.actores.add(cls.actor)
        cls.v2.actores.add(cls.actor)
        cls.v1.posturas.add(cls.pos_rich, cls.pos_thin)
        cls.v2.posturas.add(cls.pos_rich)

    def setUp(self):
        cache.clear()

    def test_slug_generation_and_bulk_create_collision_safety(self):
        self.assertEqual(self.cat_pov.slug, "pov")
        self.assertEqual(self.pos_rich.slug, "doggy-style")
        created = Categoria.objects.bulk_create([
            Categoria(nombre="Big Tits"),
            Categoria(nombre="Big_Tits"),
        ])
        self.assertEqual([item.slug for item in created], ["big-tits", "big-tits-2"])
        pos_batch = Postura.objects.bulk_create([
            Postura(nombre="Cowgirl"),
            Postura(nombre="Cowgirl!"),
        ])
        self.assertEqual([item.slug for item in pos_batch], ["cowgirl", "cowgirl-2"])

    def test_all_hub_routes_render_en_and_es_with_hreflang_and_structured_data(self):
        routes = [
            ("/en/popular/", "/es/populares/"),
            ("/en/latest/", "/es/recientes/"),
            ("/en/categories/", "/es/categorias/"),
            ("/en/categories/pov/", "/es/categorias/pov/"),
            ("/en/actors/", "/es/actores/"),
            ("/en/studios/", "/es/estudios/"),
            (f"/en/studios/velvet-studios-{self.studio.pk}/", f"/es/estudios/velvet-studios-{self.studio.pk}/"),
        ]
        for en_path, es_path in routes:
            for current in (en_path, es_path):
                with self.subTest(path=current):
                    response = self.client.get(current)
                    self.assertEqual(response.status_code, 200)
                    html = response.content.decode()
                    head = HeadParser(html)
                    self.assertEqual(head.matching("link", "rel", "canonical"), [{"rel": "canonical", "href": f"https://soplax.example{current}"}])
                    self.assertIn(f'hreflang="en" href="https://soplax.example{en_path}"', html)
                    self.assertIn(f'hreflang="es" href="https://soplax.example{es_path}"', html)
                    self.assertIn(f'hreflang="x-default" href="https://soplax.example{en_path}"', html)
                    self.assertIn('"@type":"CollectionPage"', html)
                    self.assertIn('"@type":"ItemList"', html)
                    self.assertIn('"@type":"BreadcrumbList"', html)
                    self.assertNotIn('style="', html)
                    self.assertIn('class="site-nav"', html)
                    self.assertIn('aria-current="page"', html)
                    self.assertNotIn("/positions/", html)
                    self.assertNotIn("/posturas/", html)

    def test_retired_positions_return_410_and_categories_enforce_anti_thin_content_and_plurals(self):
        for retired in ("/en/positions/", "/es/posturas/", "/en/positions/doggy-style/", "/es/posturas/doggy-style/"):
            with self.subTest(path=retired):
                gone = self.client.get(retired)
                self.assertEqual(gone.status_code, 410)
                self.assertEqual(gone["X-Robots-Tag"], "noindex, nofollow")

        # Category with only 1 video is accessible to visitors, uses singular grammar, and stays noindex until >= 2 videos.
        thin_cat = self.client.get(self.cat_thin.get_absolute_url())
        self.assertEqual(thin_cat.status_code, 200)
        thin_html = thin_cat.content.decode()
        self.assertEqual(
            HeadParser(thin_html).matching("meta", "name", "robots"),
            [{"name": "robots", "content": "noindex, follow"}],
        )
        self.assertIn("Watch 1 free HD Single Tag porn video on SoplaX. Full scene updated daily.", thin_html)
        self.assertNotIn('"@type":"CollectionPage"', thin_html)

        # Category with >= 2 videos is indexable.
        rich_cat = self.client.get(self.cat_pov.get_absolute_url())
        self.assertEqual(HeadParser(rich_cat.content.decode()).matching("meta", "name", "robots"), [])

        # Empty category is noindex and hidden from directory; thin 1-video category is hidden when rich categories exist.
        empty_cat = self.client.get(self.cat_empty.get_absolute_url())
        self.assertEqual(
            HeadParser(empty_cat.content.decode()).matching("meta", "name", "robots"),
            [{"name": "robots", "content": "noindex, follow"}],
        )
        cat_dir = self.client.get(reverse("categories_index"))
        self.assertContains(cat_dir, "POV")
        self.assertNotContains(cat_dir, "Single Tag")
        self.assertNotContains(cat_dir, "Empty Niche")

        # Single-video studio uses singular grammar.
        solo_studio = Estudio.objects.create(nombre="Solo Films", estado=EstadoRevision.APROBADO)
        Videos.objects.create(nombre="Solo Studio Clip", video="qa/solo-s.mp4", visitas=0, estudio=solo_studio)
        solo_resp = self.client.get(solo_studio.get_absolute_url())
        self.assertContains(solo_resp, "Watch 1 free HD porn video from Solo Films on SoplaX.")

        # Actor directory hides pending actors and sets noindex on search query.
        actor_dir = self.client.get(reverse("actors_index"))
        self.assertContains(actor_dir, "Elena Cross")
        self.assertNotContains(actor_dir, "Pending Actor")
        actor_search = self.client.get(reverse("actors_index"), {"q": "Elena"})
        search_head = HeadParser(actor_search.content.decode())
        self.assertEqual(search_head.matching("meta", "name", "robots"), [{"name": "robots", "content": "noindex, follow"}])
        self.assertEqual(search_head.matching("link", "rel", "canonical"), [])

    def test_studio_detail_redirects_old_slug_hides_pending_and_rolls_up_network(self):
        wrong = self.client.get(f"/en/studios/wrong-slug-{self.studio.pk}/")
        self.assertRedirects(wrong, self.studio.get_absolute_url(), status_code=301, fetch_redirect_response=False)
        self.assertEqual(self.client.get(f"/en/studios/pending-studio-{self.pending_studio.pk}/").status_code, 404)
        network_page = self.client.get(self.network.get_absolute_url())
        self.assertContains(network_page, self.v1.nombre)
        self.assertContains(network_page, self.studio.get_absolute_url())

    def test_studio_directory_groups_sites_under_their_approved_network(self):
        sister = Estudio.objects.create(nombre="Amber Site", red=self.network, estado=EstadoRevision.APROBADO)
        Videos.objects.create(nombre="Amber Scene", video="qa/amber.mp4", visitas=0, estudio=sister)
        Estudio.objects.create(nombre="Empty Site", red=self.network, estado=EstadoRevision.APROBADO)
        sub_network = Estudio.objects.create(nombre="Onyx Label", red=self.network, estado=EstadoRevision.APROBADO)
        deep_site = Estudio.objects.create(nombre="Deep Site", red=sub_network, estado=EstadoRevision.APROBADO)
        deep_video = Videos.objects.create(nombre="Deep Scene", video="qa/deep.mp4", visitas=0, estudio=deep_site)
        independent = Estudio.objects.create(nombre="Lone Films", estado=EstadoRevision.APROBADO)
        Videos.objects.create(nombre="Lone Scene", video="qa/lone.mp4", visitas=0, estudio=independent)
        pending_network = Estudio.objects.create(nombre="Hidden Network", estado=EstadoRevision.PENDIENTE)
        orphan = Estudio.objects.create(nombre="Orphan Site", red=pending_network, estado=EstadoRevision.APROBADO)
        Videos.objects.create(nombre="Orphan Scene", video="qa/orphan.mp4", visitas=0, estudio=orphan)

        response = self.client.get(reverse("studios_index"))
        cards = {item.nombre: item for item in response.context["items"]}
        self.assertEqual(set(cards), {"Obsidian Network", "Lone Films", "Orphan Site"})
        self.assertEqual([item.nombre for item in response.context["items"]][0], "Obsidian Network")
        self.assertEqual(cards["Obsidian Network"].video_count, 4)
        self.assertEqual(cards["Obsidian Network"].site_count, 3)
        self.assertContains(response, "4 videos · 3 sites")
        self.assertNotContains(response, "Velvet Studios")
        self.assertNotContains(response, "Hidden Network")
        self.assertContains(self.client.get("/es/estudios/"), "4 videos · 3 sitios")

        network_page = self.client.get(self.network.get_absolute_url())
        self.assertEqual(network_page.context["page"].paginator.count, 4)
        self.assertContains(network_page, deep_video.nombre)
        links = [name for name, _url in network_page.context["related_links"]]
        self.assertEqual(links, ["Velvet Studios", "Amber Site", "Deep Site"])

        sub_page = self.client.get(sub_network.get_absolute_url())
        self.assertEqual(sub_page.context["page"].paginator.count, 1)
        self.assertEqual([name for name, _url in sub_page.context["related_links"]], ["Obsidian Network", "Deep Site"])

    def test_popular_and_latest_ordering(self):
        popular = self.client.get(reverse("popular_videos"))
        latest = self.client.get(reverse("latest_videos"))
        self.assertEqual([v.pk for v in popular.context["videos"]], [self.v2.pk, self.v1.pk])
        self.assertEqual([v.pk for v in latest.context["videos"]], [self.v2.pk, self.v1.pk])

    def test_watch_page_links_categories_studio_breadcrumbs_omits_positions_and_places_description_above_recommended(self):
        response = self.client.get(self.v1.get_absolute_url())
        html = response.content.decode()
        self.assertContains(response, f'href="{self.cat_pov.get_absolute_url()}"')
        self.assertNotContains(response, f'href="{self.pos_rich.get_absolute_url()}"')
        self.assertNotContains(response, "Doggy Style")
        self.assertContains(response, f'href="{self.studio.get_absolute_url()}"')
        self.assertContains(response, f'href="{self.network.get_absolute_url()}"')
        self.assertContains(response, 'class="breadcrumbs"')
        self.assertLess(html.index('id="description-title"'), html.index('id="recommended-title"'))

    def test_simultaneous_bilingual_studio_seo_and_preview_language_switch(self):
        save_record(
            SEOSettings(),
            {
                "language_code": "en",
                "title": "SoplaX Global EN",
                "description": "English global description for US and UK.",
                "title_template": "",
                "description_template": "",
                "title_es": "SoplaX Global ES",
                "description_es": "Descripción global en español.",
            },
            actor=self.admin,
            expected_revision=0,
        )
        save_record(
            SEOTemplate(name="Categories", page_type=PageType.CATEGORY),
            {
                "active": True,
                "title": "{{titulo}} HD Porn {{separador}} {{marca}}",
                "title_es": "Videos de {{titulo}} {{separador}} {{marca}}",
            },
            actor=self.admin,
            expected_revision=0,
        )
        save_record(
            SEOOverride(video=self.v1),
            {
                "active": True,
                "title": "Custom English Title",
                "title_es": "Título Personalizado Español",
            },
            actor=self.admin,
            expected_revision=0,
        )

        # Home uses EN and ES simultaneously.
        self.assertContains(self.client.get("/en/"), "<title>SoplaX Global EN</title>")
        self.assertContains(self.client.get("/es/"), "<title>SoplaX Global ES</title>")

        # Category template renders EN and ES simultaneously.
        self.assertContains(self.client.get("/en/categories/pov/"), "<title>POV HD Porn · SoplaX</title>")
        self.assertContains(self.client.get("/es/categorias/pov/"), "<title>Videos de POV · SoplaX</title>")

        # Video override renders EN and ES simultaneously.
        self.assertContains(self.client.get(self.v1.get_absolute_url()), "<title>Custom English Title</title>")
        with override("es"):
            es_video_url = self.v1.get_absolute_url()
        self.assertContains(self.client.get(es_video_url), "<title>Título Personalizado Español</title>")

        # Studio preview honors preview_language=es and translates URL to /es/.
        self.client.force_login(self.admin)
        preview_es = self.client.post(
            reverse("studio_seo_preview"),
            {
                "mode": "override",
                "entity": "video",
                "key": self.v1.pk,
                "title": "Preview EN",
                "title_es": "Vista previa ES",
                "preview_language": "es",
                "active": "on",
                "revision": 1,
            },
        )
        self.assertEqual(preview_es.status_code, 200)
        payload = preview_es.json()
        self.assertEqual(payload["values"]["title"], "Vista previa ES")
        self.assertIn("/es/watch/", payload["url"])

    def test_studio_catalog_edit_updates_category_slug_and_description(self):
        self.client.force_login(self.admin)
        url = reverse("studio_catalog_edit", kwargs={"kind": "categorias", "pk": self.cat_pov.pk})
        response = self.client.post(url, {"nombre": "POV", "slug": "pov-hd", "descripcion": "Updated SEO copy."})
        self.assertRedirects(response, reverse("studio_catalog", kwargs={"kind": "categorias"}))
        self.cat_pov.refresh_from_db()
        self.assertEqual(self.cat_pov.slug, "pov-hd")
        self.assertEqual(self.cat_pov.descripcion, "Updated SEO copy.")

    def test_category_directory_thumbnail_fallback_rotates_daily_without_repeating_videos(self):
        import re
        from datetime import date
        from unittest import mock

        from ..category_covers import category_cover_urls

        Videos.objects.filter(pk=self.v1.pk).update(miniatura="upload/Miniaturas/Premium/first-scene.webp")
        Videos.objects.filter(pk=self.v2.pk).update(miniatura="upload/Miniaturas/Premium/second-scene.webp")
        cat_hd = Categoria.objects.create(nombre="Hardcore")
        self.v1.categorias.add(cat_hd)
        self.v2.categorias.add(cat_hd)
        hidden = Videos.objects.create(
            nombre="Hidden Scene", video="", miniatura="upload/Miniaturas/Premium/hidden.webp", visitas=0,
        )
        no_thumb = Videos.objects.create(nombre="No Thumb Scene", video="qa/v3.mp4", visitas=0)
        hidden.categorias.add(self.cat_pov, cat_hd)
        no_thumb.categorias.add(self.cat_pov, cat_hd)

        def scene(url):
            return re.search(r"(first|second|hidden)-scene|hidden", url).group(0)

        seen = set()
        for day in range(1, 22):
            with mock.patch("app.category_covers.timezone.localdate", return_value=date(2026, 12, day)):
                covers = category_cover_urls([self.cat_pov, cat_hd, self.cat_empty])
            self.assertEqual(set(covers), {self.cat_pov.pk, cat_hd.pk})
            self.assertNotEqual(scene(covers[self.cat_pov.pk]), scene(covers[cat_hd.pk]))
            self.assertTrue({scene(url) for url in covers.values()} <= {"first-scene", "second-scene"})
            seen.add(scene(covers[self.cat_pov.pk]))
        self.assertEqual(seen, {"first-scene", "second-scene"})

        response = self.client.get(reverse("categories_index"))
        html = response.content.decode()
        self.assertIn('class="hub-card__cover" aria-hidden="true"', html)
        self.assertRegex(html, r'<img src="[^"]*(first|second)-scene\.webp[^"]*" alt=""')
        self.assertNotIn("hidden.webp", html)

    @override_settings(INDEXNOW_KEY="abcdef1234567890")
    def test_indexnow_includes_hub_directories_and_indexable_taxonomies(self):
        out = StringIO()
        call_command("enviar_indexnow", "--dry-run", "--idioma=en", stdout=out)
        output = out.getvalue()
        self.assertIn("[DRY-RUN]", output)
        from ..seo.indexnow import collect_public_urls
        urls = collect_public_urls(languages=["en"])
        self.assertIn("https://soplax.example/en/categories/", urls)
        self.assertIn("https://soplax.example/en/categories/pov/", urls)
        self.assertNotIn("https://soplax.example/en/categories/single-tag/", urls)
        self.assertIn(f"https://soplax.example{self.studio.get_absolute_url()}", urls)
        self.assertNotIn("https://soplax.example/en/positions/", urls)
        self.assertNotIn("https://soplax.example/en/positions/doggy-style/", urls)


@override_settings(
    PUBLIC_BASE_URL="https://soplax.example",
    SFW_ENABLED=False,
    ADS_ENABLED=False,
    GOOGLE_TAG_MANAGER_ENABLED=True,
    ACCESS_GATE_ENABLED=False,
    DEVTOOLS_GUARD_ENABLED=False,
)
class HubAnalyticsTests(AnalyticsConsentMixin, TestCase):
    def test_consented_gtm_loads_on_public_hub_pages(self):
        cat = Categoria.objects.create(nombre="Solo")
        video = Videos.objects.create(nombre="Solo Clip", video="qa/solo.mp4", visitas=0)
        video.categorias.add(cat)
        for path in (reverse("categories_index"), cat.get_absolute_url(), reverse("popular_videos"), reverse("actors_index")):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertContains(response, 'src="/static/js/google-tag-manager.js" defer', count=1)
