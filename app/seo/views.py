import csv
import io
from functools import wraps

from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models import Q
from django.http import Http404, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.views.decorators.http import require_POST, require_http_methods, require_safe

from app.models import SEOChangeLog, SEOOverride, SEOSettings, SEOTemplate, Videos
from app.studio import is_studio_user, studio_required
from .forms import OverrideForm, SettingsForm, TemplateForm, default_template
from .metadata import FIELD_LABELS, ORIGIN_LABELS, load_bundle, resolve, snapshot
from .operations import find_target, restore_entry, restore_inheritance, save_record
from .reports import diagnostics, fingerprint, page_context, row_for, video_context, video_queryset
from .rules import PAGE_REGISTRY, TEXT_FIELDS, VARIABLES, PageType


def can(user, permission="view_seo"):
    return is_studio_user(user) and user.has_perm(f"app.{permission}")


def allowed(permission):
    def decorate(view):
        @wraps(view)
        @studio_required
        def wrapped(request, *args, **kwargs):
            if not can(request.user, "view_seo") or not can(request.user, permission):
                raise PermissionDenied
            response = view(request, *args, **kwargs)
            response["X-Robots-Tag"] = "noindex, nofollow"
            patch_cache_control(response, private=True, no_store=True)
            return response
        return wrapped
    return decorate


def common(user):
    return {"can_configure": can(user, "configure_seo"), "can_templates": can(user, "manage_seo_templates"),
            "can_personalize": can(user, "personalize_seo"), "can_bulk": can(user, "bulk_seo"),
            "can_history": can(user, "view_seo_history"), "can_restore": can(user, "restore_seo")}


def display(request, template, context):
    match = getattr(request, "resolver_match", None)
    url_name = match.url_name if match else ""
    tab_map = {
        "studio_seo_dashboard": "dashboard",
        "studio_seo_settings": "settings",
        "studio_seo_templates": "templates",
        "studio_seo_template_add": "templates",
        "studio_seo_template_edit": "templates",
        "studio_seo_template_action": "templates",
        "studio_seo_records": "records",
        "studio_seo_override": "records",
        "studio_seo_bulk": "records",
        "studio_seo_history": "history",
        "studio_seo_restore": "history",
    }
    return render(request, f"studio/seo/{template}.html", {
        **common(request.user),
        "seo_tab": tab_map.get(url_name, ""),
        **context,
    })


def variables():
    return [{"name": "{{" + name + "}}", "description": description, "example": example,
             "types": ", ".join(str(PageType(kind).label) for kind in types)}
            for name, (description, example, types) in VARIABLES.items()]


def errors(form, error):
    if isinstance(error, ValidationError):
        if hasattr(error, "message_dict"):
            for key, values in error.message_dict.items():
                for value in values:
                    form.add_error(key if key in form.fields else None, value)
        else:
            form.add_error(None, error)
    else:
        form.add_error(None, "No se pudo guardar. Revisa si otra sesión cambió el registro y vuelve a intentarlo.")


@require_safe
@allowed("view_seo")
def dashboard(request):
    report = diagnostics()
    indicators = [("Registros analizados", report["total"], ""), ("Metadatos resueltos", report["valid"], ""),
                  ("Solo herencia", report["inherited"], "state=inherited"), ("Con personalización", report["customized"], "state=custom")]
    indicators += [(label, len(report[key]), f"issue={key}") for key, label in (
        ("missing_title", "Títulos vacíos"), ("missing_description", "Descripciones vacías"),
        ("duplicate_title", "Posibles títulos duplicados"), ("duplicate_description", "Posibles descripciones duplicadas"))]
    configuration = SEOSettings.objects.first()
    templates = list(SEOTemplate.objects.filter(active=True))
    issues = []
    for item in [configuration, *templates]:
        if item is None:
            continue
        try:
            item.full_clean(validate_unique=False, validate_constraints=False, exclude=("updated_by",))
        except ValidationError as error:
            issues.extend(f"{'Configuración global' if isinstance(item, SEOSettings) else item.name}: {message}" for message in error.messages)
    return display(request, "dashboard", {"indicators": indicators, "templates": templates,
                                          "configuration": configuration, "configuration_issues": issues})


def edit_form(request, form, *, mode, title, context, video=None, back="studio_seo_dashboard"):
    if request.method == "POST" and form.is_valid():
        try:
            save_record(form.instance, form.cleaned_data, actor=request.user, expected_revision=form.cleaned_data["revision"])
        except (ValidationError, DatabaseError) as error:
            errors(form, error)
        else:
            messages.success(request, "Se guardaron los metadatos.")
            return redirect(back)
    return display(request, "form", {"form": form, "mode": mode, "heading": title,
        "seo_preview": resolve(context, video=video).preview(), "variables": variables(), "back": back,
        "preview_entity": "video" if video else "page", "preview_key": video.pk if video else context.page_key or "home"})


@require_http_methods(["GET", "HEAD", "POST"])
@allowed("view_seo")
def settings_edit(request):
    if request.method == "POST" and not can(request.user, "configure_seo"):
        raise PermissionDenied
    instance = SEOSettings.objects.first() or SEOSettings()
    form = SettingsForm(request.POST or None, instance=instance)
    if not can(request.user, "configure_seo"):
        for field in form.fields.values():
            field.disabled = True
    return edit_form(request, form, mode="settings",
                     title="Configuración SEO general", context=page_context("home"))


@require_safe
@allowed("view_seo")
def templates_list(request):
    return display(request, "templates", {"templates": SEOTemplate.objects.select_related("updated_by").all(), "variables": variables()})


@require_http_methods(["GET", "HEAD", "POST"])
@allowed("manage_seo_templates")
def template_edit(request, pk=None):
    instance = get_object_or_404(SEOTemplate, pk=pk) if pk else SEOTemplate(page_type=PageType.VIDEO)
    return edit_form(request, TemplateForm(request.POST or None, instance=instance), mode="template",
                     title="Editar plantilla" if pk else "Nueva plantilla", context=page_context("home"), back="studio_seo_templates")


@require_POST
@allowed("manage_seo_templates")
def template_action(request, pk, action):
    item = get_object_or_404(SEOTemplate, pk=pk)
    try:
        revision = int(request.POST.get("revision", "-1"))
    except ValueError:
        raise Http404 from None
    if action == "defaults" and request.POST.get("confirmed") != "yes":
        return display(request, "confirm", {"heading": "Restaurar los textos predeterminados", "count": 1,
            "detail": "Se reemplazarán los textos de esta plantilla. El estado activo se conserva y el cambio quedará en el historial.",
            "revision": revision, "back": "studio_seo_templates"})
    try:
        if action == "duplicate":
            if revision != item.revision:
                raise ValidationError("La plantilla cambió. Recarga antes de duplicarla.")
            data = {**snapshot(item), "name": item.name[:90] + " (copia)", "active": False}
            save_record(SEOTemplate(), data, actor=request.user, expected_revision=0, operation="duplicate")
        elif action in {"activate", "deactivate", "defaults"}:
            data = default_template(item.page_type) if action == "defaults" else {"active": action == "activate"}
            save_record(item, data, actor=request.user, expected_revision=revision, operation=action)
        else:
            raise Http404
    except (ValidationError, DatabaseError) as error:
        messages.error(request, " ".join(error.messages) if isinstance(error, ValidationError) else "No se pudo completar la operación; revisa la plantilla activa de ese tipo.")
    else:
        messages.success(request, "Plantilla actualizada.")
    return redirect("studio_seo_templates")


def target(entity, key):
    if entity == "video":
        video = get_object_or_404(Videos, pk=positive_id(key))
        item = SEOOverride.objects.filter(video=video).first() or SEOOverride(video=video)
        return item, video_context(video), video
    if entity == "page" and key in PAGE_REGISTRY:
        item = SEOOverride.objects.filter(page_key=key).first() or SEOOverride(page_key=key)
        return item, page_context(key), None
    raise Http404


def positive_id(value):
    value = str(value)
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        raise Http404
    identifier = int(value)
    if not 0 < identifier <= 9223372036854775807:
        raise Http404
    return identifier


@require_http_methods(["GET", "HEAD", "POST"])
@allowed("personalize_seo")
def override_edit(request, entity, key):
    item, context, video = target(entity, key)
    return edit_form(request, OverrideForm(request.POST or None, instance=item), mode="override",
                     title=f"Metadatos · {context.page_name}", context=context, video=video, back="studio_seo_records")


def selected_keys(request):
    issue = request.GET.get("issue", "")
    origin = request.GET.get("origin", "")
    if issue or origin:
        report = diagnostics()
        keys = None
        if issue in {"missing_title", "missing_description", "duplicate_title", "duplicate_description"}:
            keys = set(report[issue])
        if origin in ORIGIN_LABELS:
            by_origin = set(report["origins"][origin])
            keys = by_origin if keys is None else keys & by_origin
        return keys
    return None


def filtered_videos(request):
    qs = video_queryset()
    query = request.GET.get("q", "").strip()[:100]
    if query:
        qs = qs.filter(Q(nombre__icontains=query) | Q(seo_override__title__icontains=query))
    state = request.GET.get("state", "")
    custom = Q(seo_override__active=True) & (
        ~Q(seo_override__title="") | ~Q(seo_override__description="") | ~Q(seo_override__og_title="") |
        ~Q(seo_override__og_description="") | ~Q(seo_override__twitter_title="") |
        ~Q(seo_override__twitter_description="") | ~Q(seo_override__title_es="") |
        ~Q(seo_override__description_es="") | ~Q(seo_override__og_title_es="") |
        ~Q(seo_override__og_description_es="") | ~Q(seo_override__twitter_title_es="") |
        ~Q(seo_override__twitter_description_es="") | ~Q(seo_override__social_image=""))
    if state == "custom":
        qs = qs.filter(custom)
    elif state == "inherited":
        qs = qs.exclude(custom)
    keys = selected_keys(request)
    if keys is not None:
        qs = qs.filter(pk__in=[int(key.split(":")[1]) for key in keys if key.startswith("video:")])
    return qs


@require_safe
@allowed("view_seo")
def records(request):
    bundle = load_bundle()
    entity = request.GET.get("entity", "video")
    if entity in {"page", "all"}:
        keys = selected_keys(request)
        rows = [row_for(page_context(key), f"page:{key}", label, bundle=bundle)
                for key, (label, _, _) in PAGE_REGISTRY.items() if keys is None or f"page:{key}" in keys]
        query = request.GET.get("q", "").strip().casefold()
        rows = [row for row in rows if not query or query in row["label"].casefold()]
        state = request.GET.get("state", "")
        if state in {"custom", "inherited"}:
            rows = [row for row in rows if bool(row["custom_fields"]) == (state == "custom")]
        if entity == "all":
            from .reports import RecordCollection
            rows = RecordCollection(rows, filtered_videos(request), bundle)
        page = Paginator(rows, 25).get_page(request.GET.get("page"))
        rows = page.object_list
    else:
        page = Paginator(filtered_videos(request), 25).get_page(request.GET.get("page"))
        rows = [row_for(video_context(video), f"video:{video.pk}", video.nombre, video=video, bundle=bundle) for video in page.object_list]
    has_filters = any(request.GET.get(name) for name in ("q", "state", "origin", "issue")) or entity != "video"
    has_bulk_candidates = any(row.get("override_id") and row.get("custom_fields") for row in rows)
    return display(request, "records", {
        "rows": rows, "page": page, "entity": entity,
        "origins": ORIGIN_LABELS.items(), "filters": request.GET,
        "has_filters": has_filters, "has_bulk_candidates": has_bulk_candidates,
    })


@require_POST
@allowed("view_seo")
def preview(request):
    mode = request.POST.get("mode", "override")
    permission = {"settings": "configure_seo", "template": "manage_seo_templates", "override": "personalize_seo"}.get(mode)
    if not permission or not can(request.user, permission):
        raise PermissionDenied
    item, context, video = target(request.POST.get("entity", "page"), request.POST.get("key", "home"))
    if video and request.POST.get("prefix") == "seo":
        from .rules import plain
        video.nombre = plain(request.POST.get("nombre", video.nombre))[:100]
        video.descripcion = plain(request.POST.get("descripcion", video.descripcion))[:1000]
        context = video_context(video)
    bundle = load_bundle()
    if mode == "settings":
        form = SettingsForm(request.POST, instance=SEOSettings.objects.first() or SEOSettings())
    elif mode == "template":
        pk = request.POST.get("object_id")
        form = TemplateForm(request.POST, instance=get_object_or_404(SEOTemplate, pk=positive_id(pk)) if pk else SEOTemplate())
    else:
        form = OverrideForm(request.POST, instance=item, prefix=request.POST.get("prefix") or None)
    if not form.is_valid():
        return JsonResponse({"errors": form.errors.get_json_data()}, status=400)
    data = snapshot(form.instance)
    preview_language = request.POST.get("preview_language", "").strip().lower()
    if preview_language not in {"en", "es"}:
        preview_language = ""
    if mode == "settings":
        bundle["settings"] = data
    elif mode == "template":
        kind = form.cleaned_data["page_type"]
        # Preview a real record of the selected type; never invent a public route.
        if kind == PageType.VIDEO:
            video = Videos.objects.order_by("pk").first()
            if video is None:
                return JsonResponse({"errors": {"page_type": [{"message": "No hay videos para previsualizar esta plantilla."}]}}, status=400)
            context = video_context(video)
        else:
            from dataclasses import replace
            page_map = {
                PageType.INSTITUTIONAL: "privacy",
                PageType.CATEGORY: "categories",
                PageType.ACTOR: "actors",
                PageType.STUDIO: "studios",
                PageType.POSITION: "positions",
            }
            sample_titles = {
                PageType.PAGINATED: "Catalog",
                PageType.CATEGORY: "POV",
                PageType.ACTOR: "Jane Star",
                PageType.STUDIO: "Sample Studio",
                PageType.POSITION: "Missionary",
            }
            context = replace(
                page_context(page_map.get(kind, "home"), language=preview_language),
                page_type=kind,
                page_number=2 if kind == PageType.PAGINATED else 1,
                title=sample_titles.get(kind, ""),
            )
        bundle["templates"][kind] = data
    if preview_language and context.language != preview_language:
        from dataclasses import replace
        from django.urls import translate_url
        context = replace(
            context,
            language=preview_language,
            canonical=translate_url(context.canonical, preview_language) if context.canonical else "",
            public_url=translate_url(context.public_url, preview_language) if context.public_url else "",
        )
    result = resolve(context, video=video, override=data if mode == "override" else None, bundle=bundle).preview()
    report = diagnostics()
    for name in ("title", "description"):
        count = report["duplicate_counts"][name].get(fingerprint(result["values"][name]), 0)
        if count:
            result["warnings"].append(f"Posible coincidencia de {FIELD_LABELS[name].lower()} en {count} registros del diagnóstico actual.")
    return JsonResponse(result)


@require_POST
@allowed("bulk_seo")
def bulk(request):
    if not can(request.user, "personalize_seo"):
        raise PermissionDenied
    token = request.POST.get("confirmation", "")
    try:
        if token:
            payload = signing.loads(token, salt="seo-inherit", max_age=600)
            if request.POST.get("confirmed") != "yes":
                raise ValidationError("Debes confirmar la restauración.")
            if payload["user"] != request.user.pk:
                raise ValidationError("La confirmación corresponde a otra sesión.")
            count = restore_inheritance(payload["ids"], payload["versions"], actor=request.user)
            messages.success(request, f"Se restauró la herencia de {count} personalizaciones.")
            return redirect("studio_seo_records")
        ids = request.POST.getlist("selected")
        if not ids or len(ids) > 250 or not all(value.isdigit() for value in ids):
            raise ValidationError("Selecciona entre 1 y 250 personalizaciones de la lista.")
        ids = [positive_id(value) for value in ids]
        rows = list(SEOOverride.objects.filter(pk__in=ids, active=True).order_by("pk"))
        if len(rows) != len(set(ids)):
            raise ValidationError("La selección ya no coincide con las personalizaciones activas.")
        payload = {"user": request.user.pk, "ids": [row.pk for row in rows], "versions": {str(row.pk): row.revision for row in rows}}
        return display(request, "confirm", {"heading": "Restaurar herencia", "count": len(rows),
            "detail": "Los campos personalizados dejarán de aplicarse. Las observaciones y el historial se conservan.",
            "confirmation": signing.dumps(payload, salt="seo-inherit"), "back": "studio_seo_records"})
    except (ValidationError, signing.BadSignature, DatabaseError) as error:
        messages.error(request, " ".join(error.messages) if isinstance(error, ValidationError) else "La confirmación caducó o no se pudo completar la operación. No se aplicaron cambios parciales.")
        return redirect("studio_seo_records")


@require_safe
@allowed("view_seo_history")
def history(request):
    logs = SEOChangeLog.objects.select_related("actor").all()
    active_kind = request.GET.get("kind", "")
    kind_filters = (
        ("", "Todos"),
        ("settings", "Configuración"),
        ("template", "Plantillas"),
        ("override", "Personalizaciones"),
    )
    if active_kind in {"settings", "template", "override"}:
        logs = logs.filter(target_kind=active_kind)
    else:
        active_kind = ""
    return display(request, "history", {
        "page": Paginator(logs, 25).get_page(request.GET.get("page")),
        "active_kind": active_kind,
        "kind_filters": kind_filters,
    })


@require_POST
@allowed("restore_seo")
def history_restore(request, pk):
    entry = get_object_or_404(SEOChangeLog, pk=pk)
    permission = {"settings": "configure_seo", "template": "manage_seo_templates", "override": "personalize_seo"}[entry.target_kind]
    if not can(request.user, "view_seo_history") or not can(request.user, permission):
        raise PermissionDenied
    try:
        item = find_target(entry.target_kind, entry.target_key)
        if request.POST.get("confirmed") != "yes":
            return display(request, "confirm", {"heading": "Restaurar una versión anterior", "count": 1,
                "detail": f"Se aplicará la versión del registro de historial {entry.pk} como una nueva modificación.",
                "revision": item.revision, "back": "studio_seo_history"})
        restore_entry(entry, actor=request.user, expected_revision=int(request.POST.get("revision", "-1")))
        messages.success(request, "Versión restaurada y registrada como una nueva modificación.")
    except (SEOOverride.DoesNotExist, SEOTemplate.DoesNotExist, SEOSettings.DoesNotExist, ValueError, ValidationError, DatabaseError) as error:
        messages.error(request, " ".join(error.messages) if isinstance(error, ValidationError) else "No se puede restaurar un destino eliminado o modificado. No se realizaron cambios.")
    return redirect("studio_seo_history")


def csv_cell(value):
    text = str(value)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


@require_safe
@allowed("bulk_seo")
def export(request):
    bundle = load_bundle()
    def stream():
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["Entidad", "Título", "Descripción", "URL pública", "Origen título", "Origen descripción"])
        yield "\ufeff" + buffer.getvalue()
        from .reports import iter_records
        for row in iter_records(bundle):
            buffer.seek(0)
            buffer.truncate(0)
            metadata = row["metadata"]
            writer.writerow([csv_cell(value) for value in (row["key"], metadata.title, metadata.description, metadata.public_url,
                             ORIGIN_LABELS[metadata.origins["title"]], ORIGIN_LABELS[metadata.origins["description"]])])
            yield buffer.getvalue()
    response = StreamingHttpResponse(stream(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="soplax-metadatos.csv"'
    return response
