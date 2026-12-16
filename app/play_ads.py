import re
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator

from .sfw import ads_allowed


@dataclass(frozen=True)
class Placement:
    position: str
    device: str
    formats: tuple[str, ...]


@dataclass(frozen=True)
class AdSlot:
    position: str
    device: str
    format: str
    url: str = ""
    origin: str = ""

    @property
    def width(self):
        return 0 if self.format == "native" else int(self.format.partition("x")[0])

    @property
    def height(self):
        return 0 if self.format == "native" else int(self.format.partition("x")[2])


@dataclass(frozen=True)
class FeedBreak:
    after: int
    slots: tuple[AdSlot, ...]


@dataclass(frozen=True)
class AdLayout:
    top_slots: tuple[AdSlot, ...] = ()
    feed_breaks: tuple[FeedBreak, ...] = ()
    watch_banner: AdSlot | None = None
    watch_sidebar: AdSlot | None = None
    bottom_slots: tuple[AdSlot, ...] = ()
    side_slots: tuple[AdSlot, ...] = ()

    @property
    def feed_after(self):
        return self.feed_breaks[0].after if self.feed_breaks else None

    @property
    def feed_slots(self):
        return tuple(slot for item in self.feed_breaks for slot in item.slots)

    # The home page shows the mobile top banner inside the catalog, after the first video.
    @property
    def top_desktop_slots(self):
        return tuple(slot for slot in self.top_slots if slot.device == "desktop")

    @property
    def top_mobile_slots(self):
        return tuple(slot for slot in self.top_slots if slot.device == "mobile")

    @property
    def origins(self):
        slots = (
            *self.top_slots, *self.feed_slots, self.watch_banner, self.watch_sidebar, *self.bottom_slots, *self.side_slots,
        )
        return tuple(sorted({slot.origin for slot in slots if slot and slot.origin}))


RECTANGLE = ("300x250",)
HOME_TOP = (
    Placement("HOME_TOP_BANNER", "desktop", ("728x90",)),
    Placement("HOME_TOP_BANNER", "mobile", RECTANGLE),
)
# One native card per desktop row starting on row 2, staggered across columns 3, 4 and 2.
HOME_FEED_BREAKS = (
    (6, 6, (
        Placement("HOME_FEED_AD", "desktop", ("native", *RECTANGLE)),
        Placement("HOME_FEED_AD", "mobile", RECTANGLE),
    )),
    (10, 10, (
        Placement("HOME_FEED_AD_2", "desktop", ("native", *RECTANGLE)),
    )),
    (11, 12, (
        Placement("HOME_FEED_AD_3", "desktop", ("native", *RECTANGLE)),
    )),
)
# Skyscrapers beside the catalog grid; CSS shows them only where they fit outside the container.
CATALOG_SIDES = (
    Placement("HOME_SIDE_LEFT", "desktop", ("160x600",)),
    Placement("HOME_SIDE_RIGHT", "desktop", ("160x600",)),
)
# These configuration keys keep the existing ExoClick zones when moving them.
WATCH_BANNER = Placement("PLAY_TOP_BANNER", "desktop", ("728x90", "970x90"))
WATCH_MOBILE_BANNER = (Placement("PLAY_TOP_BANNER", "mobile", ("300x100",)),)
WATCH_SIDEBAR = Placement("PLAY_SIDEBAR_AD_1", "desktop", ("300x500", "300x250", "300x600"))
PLAY_FEED = (Placement("PLAY_SIDEBAR_AD_1", "mobile", RECTANGLE),)
PLAY_BOTTOM = (
    Placement("PLAY_BOTTOM_AD_1", "desktop", RECTANGLE),
    Placement("PLAY_BOTTOM_AD_1", "mobile", RECTANGLE),
    Placement("PLAY_BOTTOM_AD_2", "desktop", RECTANGLE),
    Placement("PLAY_BOTTOM_AD_3", "desktop", RECTANGLE),
)

HTTPS_URL = URLValidator(schemes=["https"])
DNS_HOST = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z][a-z0-9-]{0,61}[a-z0-9]"
)


def embed_origin(url):
    if not isinstance(url, str) or "\\" in url or any(
        character.isspace() or ord(character) < 32 or ord(character) == 127 for character in url
    ):
        return None

    try:
        HTTPS_URL(url)
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        port = parsed.port
    except (ValidationError, ValueError):
        return None

    if (
        parsed.username is not None
        or len(host) > 253
        or not DNS_HOST.fullmatch(host)
        or host.endswith((".localhost", ".local", ".internal"))
        or port == 0
    ):
        return None

    return f"https://{host}:{port}" if port and port != 443 else f"https://{host}"


def _build_layout(
    configuration,
    video_count,
    feed_specs,
    *,
    top=(),
    watch_banner=None,
    watch_sidebar=None,
    bottom=(),
    side=(),
    allow_live_preview=False,
):
    preview = settings.DEVELOPMENT and settings.DEBUG and settings.PLAY_AD_PREVIEW

    def get_slot(placement):
        variants = configuration.get(placement.position, {})
        variant = variants.get(placement.device) if isinstance(variants, dict) else None
        if preview and variant is None:
            return AdSlot(placement.position, placement.device, placement.formats[0])
        if not isinstance(variant, dict) or variant.get("enabled") is not True:
            return None

        ad_format = variant.get("format")
        if ad_format not in placement.formats:
            return None

        url = "" if preview and not allow_live_preview else variant.get("url")
        origin = embed_origin(url)
        if origin:
            return AdSlot(placement.position, placement.device, ad_format, url, origin)
        if preview:
            return AdSlot(placement.position, placement.device, ad_format)
        return None

    feed_breaks = []
    for after, min_videos, placements in feed_specs:
        if video_count < min_videos:
            continue
        slots = tuple(slot for placement in placements if (slot := get_slot(placement)))
        if slots:
            feed_breaks.append(FeedBreak(after=after, slots=slots))
    return AdLayout(
        top_slots=tuple(slot for placement in top if (slot := get_slot(placement))),
        feed_breaks=tuple(feed_breaks),
        watch_banner=get_slot(watch_banner) if watch_banner else None,
        watch_sidebar=get_slot(watch_sidebar) if watch_sidebar else None,
        bottom_slots=tuple(slot for placement in bottom if (slot := get_slot(placement))),
        side_slots=tuple(slot for placement in side if (slot := get_slot(placement))),
    )


def get_home_ad_layout(video_count, *, request=None):
    if not ads_allowed(request) or not video_count:
        return AdLayout()
    layout = _build_layout(
        settings.HOME_ADS, video_count, HOME_FEED_BREAKS, top=HOME_TOP, side=CATALOG_SIDES, allow_live_preview=True,
    )
    return replace(layout, bottom_slots=_catalog_bottom_slots())


def home_feed_desktop_cards(*, request=None):
    """Grid cells that feed ads take on a full catalog page on desktop."""
    full_page = max(min_videos for _after, min_videos, _placements in HOME_FEED_BREAKS)
    layout = get_home_ad_layout(full_page, request=request)
    return sum(any(slot.device == "desktop" for slot in item.slots) for item in layout.feed_breaks)


def _catalog_bottom_slots():
    """The rectangles under the play page's recommendations, repeated under catalog grids."""
    return _build_layout(settings.PLAY_ADS, 0, (), bottom=PLAY_BOTTOM).bottom_slots


def get_catalog_ad_layout(video_count, *, request=None):
    """The side skyscrapers and bottom rectangles, for listings such as Popular and Latest."""
    if not ads_allowed(request) or not video_count:
        return AdLayout()
    layout = _build_layout(settings.HOME_ADS, video_count, (), side=CATALOG_SIDES, allow_live_preview=True)
    return replace(layout, bottom_slots=_catalog_bottom_slots())


def get_play_ad_layout(recommendation_count, *, request=None):
    if not ads_allowed(request):
        return AdLayout()
    return _build_layout(
        settings.PLAY_ADS,
        recommendation_count,
        ((3, 3, PLAY_FEED),),
        top=WATCH_MOBILE_BANNER,
        watch_banner=WATCH_BANNER,
        watch_sidebar=WATCH_SIDEBAR,
        bottom=PLAY_BOTTOM,
    )
