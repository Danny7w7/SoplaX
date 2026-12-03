from django.db import transaction
from django.db.models.signals import post_delete, post_save

from app.models import SEOOverride, SEOSettings, SEOTemplate, Videos
from .metadata import invalidate


def changed(sender, **kwargs):
    transaction.on_commit(invalidate, using=kwargs.get("using"))


def connect():
    for model in (SEOSettings, SEOTemplate, SEOOverride, Videos):
        for signal in (post_save, post_delete):
            signal.connect(changed, sender=model, dispatch_uid=f"seo.{model.__name__}.{id(signal)}", weak=False)
