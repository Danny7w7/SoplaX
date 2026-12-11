import json
from html.parser import HTMLParser
from io import StringIO
from urllib.parse import parse_qs, urlsplit

from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse

from ..models import (
    Actor, AliasActor, Categoria, DerechosVideo, EstadoRevision, Estudio, IndiceBusqueda, RecursoMetadato, ReferenciaMetadatos,
    Videos,
)
from ..search import Filtros, analizar, buscar, corregir
from ..search_index import indexable, normalizar, reindexar, reparar_faltantes


APROBADO = EstadoRevision.APROBADO


def video(nombre, **campos):
    campos.setdefault("video", "upload/videos/sample.mp4")
    campos.setdefault("visitas", 0)
    return Videos.objects.create(nombre=nombre, **campos)


class Links(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "a" and attributes.get("rel") in ("prev", "next"):
            self.links[attributes["rel"]] = attributes["href"]


class NormalizationTests(TestCase):
    def test_text_is_folded_and_compound_words_are_also_joined(self):
        self.assertEqual(normalizar("  El RÍO-Azul!  Ri\N{COMBINING ACUTE ACCENT}o "), "el rio azul rio")
        self.assertEqual(indexable("Cute K-Pop Trio"), "cute k pop trio kpop")
        self.assertEqual(indexable("Fapper-In-Law"), "fapper in law fapperinlaw")

    def test_query_parsing_supports_phrases_exclusions_and_compound_words(self):
        consulta = analizar('stepmom "big ass" -anal k-pop a')
        self.assertEqual(
            [(clausula.palabras, clausula.negada) for clausula in consulta.clausulas],
            [(("stepmom",), False), (("big", "ass"), False), (("anal",), True), (("k", "pop"), False)],
        )
        self.assertEqual(consulta.normalizada, "stepmom big ass k pop")
        self.assertFalse(analizar("!!! ???"))
        self.assertEqual(len(analizar("x").clausulas), 1)


@override_settings(SFW_ENABLED=False)
class CatalogSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.network = Estudio.objects.create(nombre="Brazzers", estado=APROBADO)
        cls.studio = Estudio.objects.create(nombre="Brazzers Exxtra", red=cls.network, estado=APROBADO)
        cls.other_studio = Estudio.objects.create(nombre="Tushy", estado=APROBADO)
        cls.actor = Actor.objects.create(nombre="Abigaiil Morris", estado=APROBADO)
        AliasActor.objects.create(actor=cls.actor, nombre="Abby Mo", estado=APROBADO)
        AliasActor.objects.create(actor=cls.actor, nombre="Secret Draft", estado=EstadoRevision.PENDIENTE)
        cls.hidden_actor = Actor.objects.create(nombre="Withdrawn Person", estado=EstadoRevision.RETIRADO)
        cls.category = Categoria.objects.create(nombre="Big Tits")

        cls.cyclist = video(
            "Chasing Cyclist Pussy", descripcion="She rides a bicycle to the shower.",
            estudio=cls.studio, duracion_segundos=25 * 60,
        )
        cls.cyclist.actores.add(cls.actor, cls.hidden_actor)
        cls.cyclist.categorias.add(cls.category)
        ReferenciaMetadatos.objects.create(
            proveedor="theporndb", tipo="etiqueta", identificador="tag-glasses", nombre="Sun Glasses",
        )
        ReferenciaMetadatos.objects.create(
            proveedor="theporndb", tipo="video", identificador="scene-1", video=cls.cyclist,
            datos={"titulo_original": "Chasing Cyclist Pussy", "etiquetas": ["tag-glasses"]},
        )
        cls.shower = video("Shower Time", descripcion="A long talk.", estudio=cls.other_studio, duracion_segundos=8 * 60)
        cls.described = video("Morning Routine", descripcion="Ends in the shower with a cyclist.", duracion_segundos=15 * 60)
        cls.no_file = video("Cyclist Without File", video="")
        cls.private = video("Cyclist Under Review")
        DerechosVideo.objects.create(video=cls.private, estado=EstadoRevision.PENDIENTE)

    def setUp(self):
        cache.clear()

    def search(self, query="", **params):
        if query:
            params["search"] = query
        return self.client.get(reverse("home"), params)

    def ids(self, response):
        return [item.pk for item in response.context["videos"]]

    def test_search_reaches_every_metadata_field(self):
        for query in (
            "abigaiil morris", "abby mo", "brazzers exxtra", "brazzers", "big tits", "sun glasses", "glass",
            "bicycle", "CYCLIST pussy",
        ):
            with self.subTest(query=query):
                self.assertIn(self.cyclist.pk, self.ids(self.search(query)))
        for query in ("secret draft", "withdrawn person"):
            with self.subTest(query=query):
                self.assertEqual(self.ids(self.search(query)), [])

    def test_only_public_playable_videos_are_listed(self):
        ids = self.ids(self.search("cyclist"))
        self.assertNotIn(self.no_file.pk, ids)
        self.assertNotIn(self.private.pk, ids)

    def test_title_and_people_outrank_the_description(self):
        shower = self.ids(self.search("shower"))
        self.assertEqual(shower[0], self.shower.pk)
        self.assertCountEqual(shower[1:], [self.cyclist.pk, self.described.pk])
        self.assertEqual(self.ids(self.search("cyclist")), [self.cyclist.pk, self.described.pk])

    def test_phrases_and_exclusions(self):
        self.assertEqual(self.ids(self.search('"cyclist pussy"')), [self.cyclist.pk])
        self.assertEqual(self.ids(self.search('"pussy cyclist"')), [])
        self.assertEqual(self.ids(self.search("shower -brazzers")), [self.shower.pk, self.described.pk])

    def test_filters_sorting_and_pagination_keep_every_parameter(self):
        self.assertEqual(self.ids(self.search(studio=self.network.pk)), [self.cyclist.pk])
        self.assertEqual(self.ids(self.search("shower", performer=self.actor.pk)), [self.cyclist.pk])
        self.assertEqual(self.ids(self.search(category=self.category.slug)), [self.cyclist.pk])
        self.assertEqual(self.ids(self.search("shower", duration="short")), [self.shower.pk])
        self.assertEqual(self.ids(self.search("shower", duration="long")), [self.cyclist.pk])
        self.assertEqual(
            self.ids(self.search("shower", sort="longest")), [self.cyclist.pk, self.described.pk, self.shower.pk],
        )
        self.assertEqual(
            self.ids(self.search("shower", sort="newest")), [self.described.pk, self.shower.pk, self.cyclist.pk],
        )
        # Invalid values are ignored instead of failing.
        self.assertEqual(self.search("shower", studio="abc", duration="forever", sort="random").status_code, 200)

        for number in range(25):
            video(f"Shower clip {number}", estudio=self.other_studio)
        first = self.search("shower", studio=self.other_studio.pk, sort="newest")
        next_url = Links(first.content.decode()).links["next"]
        self.assertEqual(
            parse_qs(urlsplit(next_url).query),
            {"search": ["shower"], "studio": [str(self.other_studio.pk)], "sort": ["newest"], "page": ["2"]},
        )
        self.assertEqual(len(self.client.get(next_url).context["videos"]), 2)

    def test_filter_only_pages_are_results_pages(self):
        response = self.search(studio=self.other_studio.pk)
        self.assertContains(response, "Filtered videos")
        self.assertContains(response, '<meta name="robots" content="noindex, follow">', html=True)
        self.assertNotContains(response, 'rel="canonical"')
        self.assertNotContains(response, 'id="hero-title"')

    def test_results_page_offers_facets_active_filters_and_featured_profile(self):
        response = self.search("abigaiil morris")
        self.assertContains(response, 'class="entity-card"')
        self.assertContains(response, f'href="{self.actor.get_absolute_url()}"')
        self.assertEqual(
            response.context["search_facets"]["studio"], [(str(self.studio.pk), "Brazzers Exxtra", 1)],
        )
        self.assertContains(response, f'<option value="{self.studio.pk}">Brazzers Exxtra (1)</option>', html=True)
        self.assertContains(response, f'<option value="{self.actor.pk}">Abigaiil Morris (1)</option>', html=True)
        self.assertNotContains(response, "Withdrawn Person")

        filtered = self.search("shower", performer=self.actor.pk, duration="long")
        self.assertEqual(
            [item["value"] for item in filtered.context["active_filters"]], ["Abigaiil Morris", "Over 20 min"],
        )
        remove = filtered.context["active_filters"][0]["remove_url"]
        self.assertEqual(parse_qs(urlsplit(remove).query), {"search": ["shower"], "duration": ["long"]})

    def test_typos_are_corrected_or_suggested(self):
        corrected = self.search("brazers")
        self.assertEqual(self.ids(corrected), [self.cyclist.pk])
        self.assertEqual(corrected.context["search_corrected"], "brazzers")
        self.assertContains(corrected, "Showing results for")

        self.assertEqual(self.ids(self.search("abigail morris")), [self.cyclist.pk])
        self.assertEqual(self.ids(self.search("zzzzqqq")), [])

    def test_empty_results_suggest_popular_profiles(self):
        response = self.search("nothing matches this")
        self.assertContains(response, "No videos found.")
        self.assertContains(response, "Popular performers")
        self.assertContains(response, f'href="{self.actor.get_absolute_url()}"')

    def test_symbols_only_return_no_results(self):
        self.assertEqual(self.ids(self.search("!!! ???")), [])


class SearchIndexSyncTests(TestCase):
    def test_missing_rows_are_built_before_searching(self):
        Videos.objects.bulk_create([Videos(nombre="Bulk Loaded Clip", video="upload/videos/a.mp4", visitas=0)])
        self.assertFalse(IndiceBusqueda.objects.exists())
        self.assertEqual([item.nombre for item in buscar("bulk loaded").videos], ["Bulk Loaded Clip"])
        self.assertTrue(IndiceBusqueda.objects.exists())

    def test_changes_to_related_records_reach_the_index(self):
        item = video("Plain Title")
        actor = Actor.objects.create(nombre="First Name", estado=APROBADO)
        with self.captureOnCommitCallbacks(execute=True):
            item.actores.add(actor)
        self.assertIn("first name", IndiceBusqueda.objects.get(video=item).personas)

        with self.captureOnCommitCallbacks(execute=True):
            actor.nombre = "Renamed Star"
            actor.save()
        self.assertIn("renamed star", IndiceBusqueda.objects.get(video=item).personas)

        with self.captureOnCommitCallbacks(execute=True):
            AliasActor.objects.create(actor=actor, nombre="Stage Alias", estado=APROBADO)
        self.assertIn("stage alias", IndiceBusqueda.objects.get(video=item).personas)

        studio = Estudio.objects.create(nombre="Original Studio", estado=APROBADO)
        with self.captureOnCommitCallbacks(execute=True):
            item.estudio = studio
            item.save()
        with self.captureOnCommitCallbacks(execute=True):
            studio.nombre = "Renamed Studio"
            studio.save()
        self.assertEqual(IndiceBusqueda.objects.get(video=item).estudio, "renamed studio")

        with self.captureOnCommitCallbacks(execute=True):
            ReferenciaMetadatos.objects.create(
                proveedor="theporndb", tipo="video", identificador="scene-x", video=item,
                datos={"titulo_original": "Original Scene Title", "etiquetas": []},
            )
        self.assertIn("original scene title", IndiceBusqueda.objects.get(video=item).titulo)

        with self.captureOnCommitCallbacks(execute=True):
            actor.videos.clear()
        self.assertEqual(IndiceBusqueda.objects.get(video=item).personas, "")

    def test_unrelated_field_updates_keep_the_row(self):
        item = video("Stable Title")
        reindexar([item.pk])
        item.visitas = 5
        item.save(update_fields=["visitas"])
        self.assertTrue(IndiceBusqueda.objects.filter(video=item).exists())
        item.nombre = "Changed Title"
        item.save(update_fields=["nombre"])
        self.assertFalse(IndiceBusqueda.objects.filter(video=item).exists())
        self.assertEqual(reparar_faltantes(), 1)
        self.assertEqual(IndiceBusqueda.objects.get(video=item).titulo, "changed title")

    def test_rebuild_command_simulates_by_default(self):
        video("Command Clip")
        IndiceBusqueda.objects.all().delete()
        output = StringIO()
        call_command("reconstruir_indice_busqueda", stdout=output)
        self.assertIn("Simulación: 1 videos por indexar", output.getvalue())
        self.assertFalse(IndiceBusqueda.objects.exists())
        call_command("reconstruir_indice_busqueda", "--aplicar", stdout=output)
        self.assertIn("Aplicado: 1 filas reconstruidas", output.getvalue())
        self.assertEqual(IndiceBusqueda.objects.get().titulo, "command clip")

    def test_corrections_only_touch_unknown_words(self):
        video("Brazzers Night", estudio=Estudio.objects.create(nombre="Brazzers", estado=APROBADO))
        reparar_faltantes()
        self.assertEqual(corregir(analizar("brazers night")).original, "brazzers night")
        self.assertIsNone(corregir(analizar("brazz night")))
        self.assertIsNone(corregir(analizar("-brazers")))


class SearchSuggestTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.actor = Actor.objects.create(nombre="Abigaiil Morris", estado=APROBADO)
        cls.studio = Estudio.objects.create(nombre="Brazzers Exxtra", estado=APROBADO)
        cls.category = Categoria.objects.create(nombre="Athletic")
        cls.item = video(
            "Chasing Cyclist", estudio=cls.studio, duracion_segundos=1575,
            miniatura="upload/Miniaturas/Premium/chasing.webp",
        )
        cls.item.actores.add(cls.actor)
        cls.item.categorias.add(cls.category)

    def setUp(self):
        cache.clear()

    def suggest(self, query, **extra):
        return self.client.get(reverse("search_suggest"), {"q": query}, **extra)

    @override_settings(SFW_ENABLED=False)
    def test_returns_videos_and_profiles_as_private_noindex_json(self):
        response = self.suggest("abig")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")
        self.assertIn("private", response["Cache-Control"])
        data = response.json()
        self.assertEqual(data["videos"], [{
            "title": "Chasing Cyclist", "url": self.item.get_absolute_url(),
            "thumbnail": self.item.miniatura.url, "duration": "26:15",
        }])
        self.assertEqual(data["performers"], [
            {"name": "Abigaiil Morris", "url": self.actor.get_absolute_url(), "count": 1, "image": ""},
        ])
        self.assertEqual(data["searchUrl"], f"{reverse('home')}?search=abig")

        studios = self.suggest("brazz ex").json()
        self.assertEqual([item["name"] for item in studios["studios"]], ["Brazzers Exxtra"])
        categories = self.suggest("athl").json()
        self.assertEqual([item["url"] for item in categories["categories"]], [self.category.get_absolute_url()])

    @override_settings(SFW_ENABLED=False)
    def test_studios_and_categories_include_thumbnails(self):
        logo = RecursoMetadato.objects.create(
            estudio=self.studio, tipo="logo", archivo="upload/metadatos/logo.webp", autorizacion="ok", estado=APROBADO,
        )
        studios = self.suggest("brazz").json()["studios"]
        self.assertEqual(studios[0]["image"], logo.archivo.url)
        categories = self.suggest("athl").json()["categories"]
        # Sin fotogramas de marcadores, la portada de respaldo es la miniatura de un video de la categoría.
        self.assertEqual(categories[0]["image"], self.item.miniatura.url)

        results = self.client.get(reverse("home"), {"search": "athletic"})
        self.assertContains(results, 'class="entity-card__media entity-card__media--wide"')
        self.assertContains(results, "Miniaturas/Premium/chasing.webp", count=2)

    def test_sfw_mode_hides_thumbnails(self):
        RecursoMetadato.objects.create(
            estudio=self.studio, tipo="logo", archivo="upload/metadatos/logo.webp", autorizacion="ok", estado=APROBADO,
        )
        with override_settings(SFW_ENABLED=True):
            data = self.suggest("chasing").json()
            categories = self.suggest("athl").json()["categories"]
            studios = self.suggest("brazz").json()["studios"]
        self.assertEqual(data["videos"][0]["thumbnail"], "")
        self.assertEqual(categories[0]["image"], "")
        # Un logo no es explícito: se muestra también con SFW, como en el directorio de estudios.
        self.assertTrue(studios[0]["image"])

    def test_typos_and_short_queries(self):
        corrected = self.suggest("chasng cyclist").json()
        self.assertEqual(corrected["correction"], "chasing cyclist")
        self.assertEqual(len(corrected["videos"]), 1)
        short = self.suggest("a").json()
        self.assertEqual((short["videos"], short["performers"]), ([], []))

    def test_rate_limit(self):
        for _ in range(120):
            self.assertEqual(self.suggest("ch").status_code, 200)
        limited = self.suggest("ch")
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(json.loads(limited.content), {"error": "rate_limited"})

    def test_header_wires_the_combobox(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, 'role="combobox"')
        self.assertContains(response, 'aria-controls="search-suggest"')
        self.assertContains(response, f'data-endpoint="{reverse("search_suggest")}"')

    def test_suggestion_labels_with_placeholders_are_translated(self):
        response = self.client.get("/es/")
        self.assertContains(response, 'data-all-label="Ver todos los resultados de «%s»"')
        self.assertContains(response, 'data-count-other="%s videos"')
        self.assertContains(response, 'data-status-label="%s sugerencias disponibles.')


class SearchEngineTests(TestCase):
    """Comportamiento propio de PostgreSQL: prefijos de varias palabras y coincidencias aproximadas."""

    def setUp(self):
        if connection.vendor != "postgresql":
            self.skipTest("Requiere PostgreSQL.")
        cache.clear()

    def test_prefixes_ranking_and_fuzzy_fallback(self):
        actor = Actor.objects.create(nombre="Abigaiil Morris", estado=APROBADO)
        first = video("Abigaiil Rides Again")
        first.actores.add(actor)
        second = video("Morning Routine", descripcion="Abigaiil Morris appears at the end.")
        reparar_faltantes()
        self.assertEqual([item.pk for item in buscar("abig morr").videos], [first.pk, second.pk])
        approximate = buscar("abigiail moriss")
        self.assertTrue(approximate.aproximada or approximate.corregida)
        self.assertIn(first.pk, [item.pk for item in approximate.videos])
        self.assertTrue(IndiceBusqueda.objects.filter(video=first, vector__isnull=False).exists())

    def test_filters_are_combined_with_full_text(self):
        studio = Estudio.objects.create(nombre="Vixen", estado=APROBADO)
        kept = video("Sexy Wife", estudio=studio)
        video("Sexy Neighbor")
        reparar_faltantes()
        self.assertEqual([item.pk for item in buscar("sexy", Filtros(studio=studio.pk)).videos], [kept.pk])
