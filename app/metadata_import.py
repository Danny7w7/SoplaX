"""Plan and apply metadata changes using the local catalog and explicit source references."""

from dataclasses import dataclass, field
from datetime import date

from django.core.management.base import CommandError
from django.db.models import Q
from django.utils.text import Truncator

from .metadata_models import nombre_normalizado
from .models import (
    Actor, AliasActor, Categoria, EstadoRevision, Estudio, HuellaVideo, MarcadorVideo, Postura,
    RecursoMetadato, RedireccionCategoria, ReferenciaMetadatos, Videos,
)


CATEGORIAS = {
    "amateur": "Amateur", "anal": "Anal", "interracial": "Interracial", "spanking": "Spanking",
    "threesome": "Trío", "threesomebgg": "Trío",
}
POSTURAS = {
    "cowgirl": "Vaquera", "doggystyle": "Perrito", "reversecowgirl": "Vaquera inversa",
    "spooning": "Cucharita", "standingsex": "De pie",
}


@dataclass
class ImportPlan:
    records: list = field(default_factory=list)
    relations: list = field(default_factory=list)
    pending_labels: list = field(default_factory=list)
    matches: set = field(default_factory=set)

    def save(self, obj, fields=None):
        changes = {name: value for name, value in (fields or {}).items() if getattr(obj, name) != value}
        if obj.pk is None or changes:
            self.records.append((obj, obj.pk is None, changes))
        return obj

    def link(self, related, items):
        existing = set(related.values_list("pk", flat=True))
        additions, seen = [], set()
        for item in items:
            identity = ("pk", item.pk) if item.pk is not None else ("obj", id(item))
            if identity in seen:
                continue
            seen.add(identity)
            if item.pk is None or item.pk not in existing:
                additions.append(item)
        if additions:
            self.relations.append((related, additions))

    def apply(self):
        for obj, new, changes in self.records:
            for name, value in changes.items():
                setattr(obj, name, value)
            update_fields = list(changes)
            if isinstance(obj, ReferenciaMetadatos):
                update_fields.append("actualizado_en")
            obj.save(force_insert=new, update_fields=None if new else update_fields)
        for related, additions in self.relations:
            related.add(*additions)

    def summary(self):
        added = sum(new for _, new, _ in self.records)
        changed = len(self.records) - added
        links = sum(len(items) for _, items in self.relations)
        return f"Altas: {added}. Cambios: {changed}. Bajas: 0. Vínculos nuevos: {links}."

    def report(self, output, *, applied):
        for obj, new, changes in self.records:
            action = "Alta" if new else "Cambio"
            fields = f" ({', '.join(changes)})" if changes else ""
            name = obj.nombre if isinstance(obj, Videos) else str(obj)
            output.write(f"{action} de {obj._meta.verbose_name} «{name}»{fields}.")
        for _, items in self.relations:
            output.write(f"Vínculos: {', '.join(str(item) for item in items)}.")
        if self.pending_labels:
            output.write(f"Etiquetas por revisar: {', '.join(self.pending_labels)}.")
        if self.matches:
            output.write("Posibles coincidencias de archivo con videos " + ", ".join(map(str, sorted(self.matches))) + ".")
        output.write(f"{'Aplicado' if applied else 'Simulación'}. {self.summary()}")


def source_index(scene, *, lock):
    requests = Q(tipo="video", identificador=scene["id"])
    for kind, key in (("actor", "actores"), ("estudio", "estudios"), ("etiqueta", "etiquetas")):
        if scene[key]:
            requests |= Q(tipo=kind, identificador__in=[item["id"] for item in scene[key]])
    refs = ReferenciaMetadatos.objects.filter(requests, proveedor=scene["proveedor"]).order_by("pk")
    if lock:
        refs = refs.select_for_update()
    return {(ref.tipo, ref.identificador): ref for ref in refs}


def source_reference(plan, refs, provider, kind, entry, *, auto_approve=False, **owner):
    key = kind, entry["id"]
    reference = refs.get(key)
    should_approve = auto_approve and (
        kind != "etiqueta"
        or owner.get("categoria") is not None
        or owner.get("postura") is not None
        or (reference is not None and (reference.categoria_id is not None or reference.postura_id is not None))
    )
    if reference is None:
        extra = {"estado": EstadoRevision.APROBADO} if should_approve else {}
        reference = ReferenciaMetadatos(
            proveedor=provider, tipo=kind, identificador=entry["id"], nombre=entry["nombre"],
            datos=entry["datos"], **extra, **owner,
        )
        plan.save(reference)
    else:
        changes = {"nombre": entry["nombre"], "datos": entry["datos"]}
        if kind == "etiqueta":
            if owner.get("categoria") is not None and reference.categoria_id is None and reference.postura_id is None:
                changes["categoria"] = owner["categoria"]
            elif owner.get("postura") is not None and reference.postura_id is None and reference.categoria_id is None:
                changes["postura"] = owner["postura"]
        if should_approve and reference.estado == EstadoRevision.PENDIENTE:
            changes["estado"] = EstadoRevision.APROBADO
        plan.save(reference, changes)
    return reference


def stage_resources(plan, source, existing, items, **owner):
    known = existing.get(source.pk, set()) if source.pk is not None else set()
    for item in items:
        if (item["tipo"], item["url_origen"]) not in known:
            plan.save(RecursoMetadato(referencia=source, **owner, **item))


def plan_actor_source(actor, performer, *, provider):
    actor = Actor.objects.select_for_update().get(pk=actor.pk)
    if actor.estado == EstadoRevision.RETIRADO:
        raise CommandError("El perfil está retirado.")
    kind = ReferenciaMetadatos.Tipo.ACTOR
    references = ReferenciaMetadatos.objects.select_for_update().filter(
        Q(actor=actor) | Q(identificador=performer["id"]), proveedor=provider, tipo=kind,
    ).order_by("pk")
    by_key = {}
    data = performer["datos"].copy()
    assets = {}
    for source in references:
        if source.actor_id != actor.pk:
            raise CommandError("Este perfil de ThePornDB ya está vinculado a otro actor.")
        if source.identificador != performer["id"]:
            raise CommandError("El actor ya tiene otro perfil de este proveedor. Revisa su identidad.")
        by_key[kind, source.identificador] = source
        if "creditos" in source.datos:
            data["creditos"] = source.datos["creditos"]
        assets[source.pk] = set(RecursoMetadato.objects.filter(referencia=source).values_list("tipo", "url_origen"))

    plan = ImportPlan()
    reference = source_reference(plan, by_key, provider, kind, {**performer, "datos": data}, actor=actor)
    stage_resources(plan, reference, assets, performer["recursos"], actor=actor)
    return plan


def name_index(items):
    result = {}
    for item in items:
        result.setdefault(nombre_normalizado(item.nombre), []).append(item)
    return result


def studio_catalog(plan, scene, refs, assets, *, auto_approve=False):
    names = name_index(Estudio.objects.order_by("pk"))
    resolved, numeric_ids = {}, {}
    existing_links = dict(ReferenciaMetadatos.objects.filter(
        proveedor=scene["proveedor"], tipo="estudio",
    ).values_list("estudio_id", "identificador"))
    for item in scene["estudios"]:
        source = refs.get(("estudio", item["id"]))
        key = nombre_normalizado(item["nombre"])
        matches = names.get(key, [])
        if source is not None:
            studio = source.estudio
        else:
            if len(matches) > 1:
                raise CommandError(f"El estudio «{item['nombre']}» es ambiguo en SoplaX.")
            studio = next(iter(matches), None)
            if studio and existing_links.get(studio.pk):
                raise CommandError(f"El estudio «{item['nombre']}» ya tiene otra identidad de esta fuente.")
            if studio is None:
                data = item["datos"]
                studio = Estudio(
                    nombre=item["nombre"],
                    red=resolved.get(data["red"]),
                    superior=resolved.get(data["superior"]),
                    estado=EstadoRevision.APROBADO if auto_approve else EstadoRevision.PENDIENTE,
                )
                plan.save(studio)
                names.setdefault(key, []).append(studio)
            elif any(studio is selected for selected in resolved.values()):
                raise CommandError(f"El estudio «{item['nombre']}» es ambiguo en esta respuesta.")
        if auto_approve and studio.pk is not None and studio.estado == EstadoRevision.PENDIENTE:
            plan.save(studio, {"estado": EstadoRevision.APROBADO})
        resolved[item["id"]] = studio
        if item["datos"].get("id_numerico") is not None:
            numeric_ids[item["datos"]["id_numerico"]] = studio
        source = source_reference(
            plan, refs, scene["proveedor"], "estudio", item, auto_approve=auto_approve, estudio=studio
        )
        stage_resources(plan, source, assets, item["recursos"], estudio=studio)
    return resolved, numeric_ids


def actor_catalog(plan, scene, refs, assets, studios_by_id, *, auto_approve=False):
    names = name_index(Actor.objects.order_by("pk"))
    aliases = {}
    for alias in AliasActor.objects.select_related("actor").filter(estado=EstadoRevision.APROBADO):
        aliases.setdefault(alias.normalizado, []).append(alias.actor)
    known_aliases = set(AliasActor.objects.values_list("actor_id", "normalizado"))
    existing_links = dict(ReferenciaMetadatos.objects.filter(
        proveedor=scene["proveedor"], tipo="actor",
    ).values_list("actor_id", "identificador"))
    resolved, claimed = [], {}
    for item in scene["actores"]:
        source = refs.get(("actor", item["id"]))
        credits = item["creditos"]
        if source is not None:
            actor = source.actor
        else:
            keys = {nombre_normalizado(item["nombre"]), *(nombre_normalizado(x["nombre"]) for x in credits)}
            matches = {actor for key in keys if key for actor in (*names.get(key, []), *aliases.get(key, []))}
            if len(matches) > 1:
                raise CommandError(f"El nombre del actor «{item['nombre']}» es ambiguo. Revisa el perfil y los alias.")
            actor = next(iter(matches), None)
            if actor and existing_links.get(actor.pk):
                raise CommandError(f"El actor «{item['nombre']}» ya tiene otra identidad de esta fuente.")
            if actor is None:
                actor_defaults = {"nombre": item["nombre"]}
                if auto_approve:
                    actor_defaults["estado"] = EstadoRevision.APROBADO
                    if bio := item["datos"].get("biografia"):
                        actor_defaults["biografia"] = bio
                    if start := item["datos"].get("inicio_carrera"):
                        actor_defaults["inicio_carrera"] = start
                    if end := item["datos"].get("fin_carrera"):
                        actor_defaults["fin_carrera"] = end
                if genero := item["datos"].get("genero"):
                    actor_defaults["genero"] = genero
                actor = plan.save(Actor(**actor_defaults))
        actor_changes = {}
        if actor.pk is not None and not actor.genero and item["datos"].get("genero"):
            actor_changes["genero"] = item["datos"]["genero"]
        if auto_approve and actor.pk is not None and actor.estado == EstadoRevision.PENDIENTE:
            actor_changes["estado"] = EstadoRevision.APROBADO
            if not actor.biografia and item["datos"].get("biografia"):
                actor_changes["biografia"] = item["datos"]["biografia"]
            if actor.inicio_carrera is None and item["datos"].get("inicio_carrera"):
                actor_changes["inicio_carrera"] = item["datos"]["inicio_carrera"]
            if actor.fin_carrera is None and item["datos"].get("fin_carrera"):
                actor_changes["fin_carrera"] = item["datos"]["fin_carrera"]
        if actor_changes:
            plan.save(actor, actor_changes)
        key = nombre_normalizado(actor.nombre)
        if key in claimed and (not source or actor.pk is None or actor.pk != claimed[key]):
            raise CommandError(f"El nombre del actor «{item['nombre']}» es ambiguo en esta escena.")
        if key not in claimed:
            claimed[key] = actor.pk
            resolved.append(actor)
        item = {**item, "datos": {**item["datos"], "creditos": credits}}
        source = source_reference(
            plan, refs, scene["proveedor"], "actor", item, auto_approve=auto_approve, actor=actor
        )
        stage_resources(plan, source, assets, item["recursos"], actor=actor)
        seen_aliases = set()
        for entry in credits:
            alias_key = nombre_normalizado(entry["nombre"])
            if not alias_key or alias_key == key or alias_key in seen_aliases or (actor.pk, alias_key) in known_aliases:
                continue
            seen_aliases.add(alias_key)
            if actor.pk is not None:
                known_aliases.add((actor.pk, alias_key))
            plan.save(AliasActor(
                actor=actor, nombre=entry["nombre"], proveedor=scene["proveedor"],
                identificador=entry["id"], estudio=studios_by_id.get(entry["estudio_id"]),
                estado=EstadoRevision.APROBADO if auto_approve else EstadoRevision.PENDIENTE,
            ))
    return resolved


def category_indexes():
    """Índices por nombre normalizado y exacto. Los nombres de categorías unidas o renombradas
    resuelven a su destino, así una importación no vuelve a crearlas."""
    all_categories = list(Categoria.objects.all())
    categories = name_index(all_categories)
    category_exact = {item.nombre.casefold(): item for item in all_categories}
    for redirect in RedireccionCategoria.objects.select_related("destino").exclude(nombre=""):
        categories.setdefault(nombre_normalizado(redirect.nombre), [redirect.destino])
        category_exact.setdefault(redirect.nombre.casefold(), redirect.destino)
    return categories, category_exact


def tag_catalog(plan, scene, refs, *, auto_approve=False):
    all_positions = list(Postura.objects.all())
    categories, category_exact = category_indexes()
    positions = name_index(all_positions)
    position_exact = {item.nombre.casefold(): item for item in all_positions}
    mapped_categories, mapped_positions = {}, {}
    for item in scene["etiquetas"]:
        tag = refs.get(("etiqueta", item["id"]))
        suggested = {}
        needs_mapping = tag is None or (
            auto_approve
            and tag.estado == EstadoRevision.PENDIENTE
            and tag.categoria_id is None
            and tag.postura_id is None
        )
        if needs_mapping:
            key = nombre_normalizado(item["nombre"])
            cat_label = CATEGORIAS.get(key, item["nombre"]).strip()[:100].strip()
            pos_label = POSTURAS.get(key, item["nombre"]).strip()[:100].strip()
            cat = categories.get(nombre_normalizado(cat_label), [])
            position = positions.get(nombre_normalizado(pos_label), [])
            if len(cat) == 1 and not position:
                suggested["categoria"] = cat[0]
            elif len(position) == 1 and not cat:
                suggested["postura"] = position[0]
            elif auto_approve:
                if key in POSTURAS and pos_label:
                    created_pos = position_exact.get(pos_label.casefold())
                    if created_pos is None:
                        created_pos = plan.save(Postura(nombre=pos_label))
                        position_exact[pos_label.casefold()] = created_pos
                        positions.setdefault(nombre_normalizado(pos_label), []).append(created_pos)
                    suggested["postura"] = created_pos
                elif cat_label:
                    created_cat = category_exact.get(cat_label.casefold())
                    if created_cat is None:
                        created_cat = plan.save(Categoria(nombre=cat_label))
                        category_exact[cat_label.casefold()] = created_cat
                        categories.setdefault(nombre_normalizado(cat_label), []).append(created_cat)
                    suggested["categoria"] = created_cat
        elif auto_approve and tag.estado == EstadoRevision.PENDIENTE and (tag.categoria_id or tag.postura_id):
            if tag.categoria_id:
                suggested["categoria"] = tag.categoria
            elif tag.postura_id:
                suggested["postura"] = tag.postura

        tag = source_reference(
            plan, refs, scene["proveedor"], "etiqueta", item, auto_approve=auto_approve, **suggested
        )
        resolved_cat = suggested.get("categoria") or (tag.categoria if tag.categoria_id else None)
        resolved_pos = suggested.get("postura") or (tag.postura if tag.postura_id else None)
        effective_approved = tag.estado == EstadoRevision.APROBADO or (
            auto_approve and tag.estado == EstadoRevision.PENDIENTE and (resolved_cat is not None or resolved_pos is not None)
        )
        if effective_approved and resolved_cat is not None:
            mapped_categories[nombre_normalizado(resolved_cat.nombre) or id(resolved_cat)] = resolved_cat
        elif effective_approved and resolved_pos is not None:
            mapped_positions[nombre_normalizado(resolved_pos.nombre) or id(resolved_pos)] = resolved_pos
        elif tag.estado not in (EstadoRevision.RECHAZADO, EstadoRevision.RETIRADO):
            plan.pending_labels.append(item["nombre"])
    return list(mapped_categories.values()), list(mapped_positions.values())


def fill_blanks(plan, video, scene, actors, studio, categories, positions, *, auto_approve=False):
    data = scene["datos"]
    fields = {}
    if video.duracion_original_segundos is None and data.get("duracion_segundos"):
        fields["duracion_original_segundos"] = data["duracion_segundos"]
    if not video.descripcion.strip() and data["descripcion_original"]:
        fields["descripcion"] = Truncator(data["descripcion_original"]).chars(1000)
    if video.fecha_estreno is None and data["fecha_estreno"]:
        fields["fecha_estreno"] = date.fromisoformat(data["fecha_estreno"])
    studio_ok = studio and (
        studio.estado == EstadoRevision.APROBADO
        or (auto_approve and studio.estado == EstadoRevision.PENDIENTE)
    )
    if video.estudio_id is None and studio_ok:
        fields["estudio"] = studio
    if fields:
        plan.save(video, fields)
    eligible_actors = [
        actor for actor in actors
        if actor.estado == EstadoRevision.APROBADO
        or (auto_approve and actor.estado == EstadoRevision.PENDIENTE)
    ]
    for related, items in (
        (video.actores, eligible_actors),
        (video.categorias, categories),
        (video.posturas, positions),
    ):
        if items and (auto_approve or not related.exists()):
            plan.link(related, items)


def stage_times_and_hashes(plan, video, source, scene, *, auto_approve=False):
    if source.pk is None:
        existing_markers, hashes = {}, {}
    else:
        existing_markers = {row.identificador: row for row in MarcadorVideo.objects.filter(referencia=source)}
        hashes = {(row.algoritmo, row.valor): row for row in HuellaVideo.objects.filter(referencia=source)}
    duration = video.duracion_segundos
    for marker in scene["marcadores"]:
        start = marker["inicio"]
        end = marker["fin"]
        if duration is not None and end is not None and end > duration and start < duration:
            end = duration
        can_approve_marker = (
            auto_approve
            and bool(video.video)
            and duration is not None
            and start < duration
            and (end or 0) <= duration
        )
        existing = existing_markers.get(marker["id"])
        if existing is None:
            plan.save(MarcadorVideo(
                video=video,
                referencia=source,
                identificador=marker["id"],
                titulo=marker["titulo"],
                inicio=start,
                fin=end,
                estado=EstadoRevision.APROBADO if can_approve_marker else EstadoRevision.PENDIENTE,
                archivo_validado=video.video.name if can_approve_marker else "",
            ))
        elif auto_approve and existing.estado == EstadoRevision.PENDIENTE:
            existing_end = existing.fin
            if duration is not None and existing_end is not None and existing_end > duration and existing.inicio < duration:
                existing_end = duration
            if bool(video.video) and duration is not None and existing.inicio < duration and (existing_end or 0) <= duration:
                changes = {
                    "estado": EstadoRevision.APROBADO,
                    "archivo_validado": video.video.name,
                }
                if existing_end != existing.fin:
                    changes["fin"] = existing_end
                plan.save(existing, changes)
    duplicate_keys = Q()
    for item in scene["huellas"]:
        kind, value = item["algoritmo"], item["valor"]
        existing = hashes.get((kind, value))
        if existing:
            plan.save(existing, {"duracion_segundos": item["duracion_segundos"], "datos_origen": item["datos_origen"]})
        else:
            plan.save(HuellaVideo(video=video, referencia=source, **item))
        duplicate_keys |= Q(algoritmo=kind, valor=value)
    if duplicate_keys:
        plan.matches.update(HuellaVideo.objects.filter(duplicate_keys).exclude(video=video).values_list("video_id", flat=True))


def plan_import(scene, video_id, expected_title, *, lock=False, complete=False, auto_approve=False):
    videos = Videos.objects.select_for_update() if lock else Videos.objects
    video = videos.filter(pk=video_id).first()
    if video is None or video.nombre != expected_title or not video.video.name:
        raise CommandError("El video debe existir, tener archivo y coincidir con el título esperado.")

    refs = source_index(scene, lock=lock)
    source = refs.get(("video", scene["id"]))
    if source and source.video_id != video.pk:
        raise CommandError("La escena de esta fuente ya está vinculada a otro video.")
    assets = {}
    for ref_id, kind, url in RecursoMetadato.objects.filter(
        referencia_id__in=[item.pk for item in refs.values()],
    ).values_list("referencia_id", "tipo", "url_origen"):
        assets.setdefault(ref_id, set()).add((kind, url))

    plan = ImportPlan()
    studios, studios_by_id = studio_catalog(plan, scene, refs, assets, auto_approve=auto_approve)
    actors = actor_catalog(plan, scene, refs, assets, studios_by_id, auto_approve=auto_approve)
    categories, positions = tag_catalog(plan, scene, refs, auto_approve=auto_approve)
    source = source_reference(
        plan, refs, scene["proveedor"], "video", scene, auto_approve=auto_approve, video=video
    )
    stage_resources(plan, source, assets, scene["recursos"], video=video)
    stage_times_and_hashes(plan, video, source, scene, auto_approve=auto_approve)
    if complete:
        fill_blanks(
            plan, video, scene, actors, studios.get(scene["datos"]["estudio"]),
            categories, positions, auto_approve=auto_approve,
        )
    return plan
