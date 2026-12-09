"""Streaming diagnostics. Cache contains counters and identifiers, never visitor data."""
import hashlib
from collections import defaultdict

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from app.models import SEOOverride, Videos
from .metadata import CACHE_ERRORS, FIELD_LABELS, ORIGIN_LABELS, SEOContext, cache_epoch, load_bundle, resolve
from .rules import META_FIELDS, PAGE_REGISTRY, PageType, summarize_meta_description


def fingerprint(value):
    return hashlib.sha256(" ".join(value.casefold().split()).encode()).hexdigest()


def video_context(video):
    url = f"{settings.PUBLIC_BASE_URL}{video.get_absolute_url()}"
    return SEOContext(PageType.VIDEO, video.nombre, summarize_meta_description(video.descripcion), video.nombre, canonical=url, public_url=url)


PAGE_DEFAULTS = {
    "popular": (
        _("Popular Free HD Porn Videos"),
        _("Watch the most popular premium porn videos completely free in HD on SoplaX, ranked by viewer activity and updated daily."),
    ),
    "latest": (
        _("Latest Free HD Porn Videos"),
        _("Stream the newest premium porn videos completely free in HD on SoplaX. Fresh full-length XXX scenes uploaded daily."),
    ),
    "categories": (
        _("Free HD Porn Categories"),
        _("Browse all free HD porn video categories on SoplaX and explore full-length premium XXX scenes by niche."),
    ),
    "actors": (
        _("Verified Pornstars & Performers"),
        _("Explore verified pornstars and adult performers on SoplaX with full-length HD video filmographies completely free."),
    ),
    "studios": (
        _("Premium Porn Studios & Networks"),
        _("Browse top adult studios and networks on SoplaX and stream full-length premium HD porn scenes completely free."),
    ),
    "privacy": (
        _("Privacy and cookies"),
        _("Learn how SoplaX uses data and cookies and how to manage your preferences."),
    ),
}


def page_context(key, *, language="", page_number=1, canonical="", public_url=""):
    label, route, kind = PAGE_REGISTRY[key]
    url = public_url or f"{settings.PUBLIC_BASE_URL}{reverse(route)}"
    title, description = PAGE_DEFAULTS.get(key, ("" if key == "home" else label, ""))
    if page_number > 1 and title:
        title = _("%(title)s · Page %(page)s") % {"title": title, "page": page_number}
    return SEOContext(
        kind,
        title=title,
        description=description,
        page_name=PAGE_DEFAULTS.get(key, (label, ""))[0] or label,
        page_number=page_number,
        page_key=key,
        canonical=canonical or url,
        public_url=url,
        language=language,
    )


def video_queryset():
    return Videos.objects.select_related("seo_override").only(
        "id", "nombre", "descripcion", "video", "seo_override",
        *(f"seo_override__{field.name}" for field in SEOOverride._meta.fields),
    ).order_by("pk")


def row_for(context, key, label, *, video=None, bundle=None):
    metadata = resolve(context, video=video, bundle=bundle)
    item = None
    if video is not None:
        try:
            item = video.seo_override
        except SEOOverride.DoesNotExist:
            pass
    elif bundle:
        item = bundle.get("pages", {}).get(context.page_key)
    if isinstance(item, SEOOverride):
        custom = [name for name in META_FIELDS if name != "image_approved" and item.active and getattr(item, name)]
        override_id = item.pk
    else:
        custom = [name for name in META_FIELDS if name != "image_approved" and item and item.get(name)]
        override_id = item.get("_pk") if item else None
    return {"key": key, "label": label or "Sin título de origen", "metadata": metadata,
            "custom_fields": custom, "override_id": override_id,
            "origins_display": [{"field": FIELD_LABELS[name], "custom": name in custom, "origin": ORIGIN_LABELS[origin]}
                                for name, origin in metadata.origins.items()],
            "edit_url": reverse("studio_seo_override", kwargs={"entity": "video" if video else "page", "key": video.pk if video else context.page_key})}


def iter_records(bundle=None):
    bundle = load_bundle() if bundle is None else bundle
    for key, (label, _, _) in PAGE_REGISTRY.items():
        yield row_for(page_context(key), f"page:{key}", label, bundle=bundle)
    for video in video_queryset().iterator(chunk_size=250):
        yield row_for(video_context(video), f"video:{video.pk}", video.nombre, video=video, bundle=bundle)


def diagnostics(*, bundle=None):
    epoch = None if connection.in_atomic_block else cache_epoch()
    key = f"seo:v1:diagnostics:{epoch}"
    if epoch:
        try:
            cached = cache.get(key)
            if cached is not None:
                return cached
        except CACHE_ERRORS:
            epoch = None
    result = {"total": 0, "valid": 0, "inherited": 0, "customized": 0,
              "missing_title": [], "missing_description": [], "duplicate_title": [], "duplicate_description": [],
              "origins": {origin: [] for origin in ("custom", "template", "global", "default")}}
    hashes = {"title": defaultdict(list), "description": defaultdict(list)}
    for row in iter_records(bundle):
        metadata, identifier = row["metadata"], row["key"]
        result["total"] += 1
        result["valid"] += bool(metadata.title and metadata.description)
        result["customized"] += bool(row["custom_fields"])
        result["inherited"] += not bool(row["custom_fields"])
        result["origins"][metadata.origins["title"]].append(identifier)
        for field in hashes:
            value = metadata.values[field]
            if not value:
                result[f"missing_{field}"].append(identifier)
            hashes[field][fingerprint(value)].append(identifier)
    result["duplicate_counts"] = {}
    for field, groups in hashes.items():
        result[f"duplicate_{field}"] = [identifier for ids in groups.values() if len(ids) > 1 for identifier in ids]
        result["duplicate_counts"][field] = {digest: len(ids) for digest, ids in groups.items() if len(ids) > 1}
    if epoch:
        try:
            cache.set(key, result, 60)
        except CACHE_ERRORS:
            pass
    return result


class RecordCollection:
    """Two registered pages plus a database-sliced video queryset; no catalog materialization."""
    def __init__(self, pages, videos, bundle):
        self.pages, self.videos, self.bundle = pages, videos, bundle

    def count(self):
        return len(self.pages) + self.videos.count()

    def __getitem__(self, value):
        start, stop = value.start or 0, value.stop
        rows = self.pages[start:stop]
        video_start, video_stop = max(0, start - len(self.pages)), max(0, stop - len(self.pages))
        if video_stop > video_start:
            rows += [row_for(video_context(video), f"video:{video.pk}", video.nombre, video=video, bundle=self.bundle)
                     for video in self.videos[video_start:video_stop]]
        return rows
