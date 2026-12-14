"""All Studio writes are validated, locked, versioned and audited in one transaction."""
from django.core.exceptions import ValidationError
from django.db import transaction

from app.models import SEOChangeLog, SEOOverride, SEOSettings, SEOTemplate
from .metadata import snapshot
from .rules import META_FIELDS


MODELS = {"settings": SEOSettings, "template": SEOTemplate, "override": SEOOverride}


def target_key(instance):
    if isinstance(instance, SEOOverride):
        return f"video:{instance.video_id}" if instance.video_id else f"page:{instance.page_key}"
    return str(instance.pk)


def editable_fields(model):
    return {field.name for field in model._meta.fields if field.editable and field.name not in {"id", "video", "page_key"}}


def save_record(instance, data, *, actor, expected_revision, source="studio", operation="update"):
    kind = next(key for key, model in MODELS.items() if isinstance(instance, model))
    model = type(instance)
    with transaction.atomic():
        existing = model.objects.select_for_update().filter(pk=instance.pk).first() if instance.pk else None
        current = existing or instance
        before = snapshot(existing) if existing else {}
        if current.revision != expected_revision:
            raise ValidationError("Este registro cambió en otra sesión. Recarga antes de guardar para conservar esos cambios.")
        for name in editable_fields(model):
            if name in data:
                setattr(current, name, data[name])
        current.full_clean()
        after = snapshot(current)
        changed = [name for name in after if before.get(name) != after[name]]
        if existing and not changed and operation != "restore":
            return current
        current.revision += 1
        current.updated_by = actor
        current.save()
        SEOChangeLog.objects.create(
            actor=actor, target_kind=kind, target_key=target_key(current),
            operation=operation if existing or operation != "update" else "create", changed_fields=changed,
            before=before, after=after, source=source,
        )
        return current


def find_target(kind, key):
    model = MODELS[kind]
    if model is SEOOverride:
        entity, identifier = key.split(":", 1)
        if entity == "video":
            return model.objects.get(video_id=int(identifier))
        return model.objects.get(page_key=identifier)
    return model.objects.get(pk=int(key))


def restore_entry(entry, *, actor, expected_revision):
    instance = find_target(entry.target_kind, entry.target_key)
    return save_record(instance, entry.after, actor=actor, expected_revision=expected_revision,
                       source="history", operation="restore")


def restore_inheritance(rows, versions, *, actor):
    """The confirmation token pins every selected override revision, not only its count."""
    with transaction.atomic():
        locked = list(SEOOverride.objects.select_for_update().filter(pk__in=rows).order_by("pk"))
        if {str(item.pk): item.revision for item in locked} != versions:
            raise ValidationError("La selección cambió desde la confirmación. Revisa nuevamente los registros.")
        for item in locked:
            data = {key: False if key == "image_approved" else "" for key in META_FIELDS}
            data["active"] = False
            save_record(item, data, actor=actor, expected_revision=item.revision, source="bulk", operation="inherit")
        return len(locked)
