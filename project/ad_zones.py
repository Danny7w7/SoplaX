"""Public ExoClick zones used when no environment override is supplied."""

DEFAULT_PREROLL_VAST_URL = "https://s.magsrv.com/v1/vast.php?idz=6116126"
DEFAULT_PAUSE_AD_VAST_URL = "https://s.magsrv.com/v1/vast.php?idz=6116484"
DEFAULT_POPUNDER_ZONE_ID = 6116456
# Video Slider: ExoClick serves it only through ad-provider.js, loaded in an isolated frame.
DEFAULT_VIDEO_SLIDER_ZONE_ID = 6131258


def _banner(zone_id, ad_format):
    return {
        "enabled": True,
        "format": ad_format,
        "url": f"https://a.magsrv.com/iframe.php?idzone={zone_id}&size={ad_format}",
    }


def _native(zone_id):
    return {
        "enabled": True,
        "format": "native",
        "url": f"https://a.magsrv.com/iframe.php?idzone={zone_id}",
    }


DEFAULT_HOME_ADS = {
    "HOME_TOP_BANNER": {
        "desktop": _banner(6112656, "728x90"),
        "mobile": _banner(6112658, "300x250"),
    },
    "HOME_FEED_AD": {
        "desktop": _native(6116096),
        "mobile": _banner(6112662, "300x250"),
    },
    "HOME_FEED_AD_2": {
        "desktop": _native(6125386),
    },
    "HOME_FEED_AD_3": {
        "desktop": _native(6125388),
    },
    "HOME_SIDE_LEFT": {
        "desktop": _banner(6131218, "160x600"),
    },
    "HOME_SIDE_RIGHT": {
        "desktop": _banner(6131228, "160x600"),
    },
}

DEFAULT_PLAY_ADS = {
    "PLAY_TOP_BANNER": {
        "desktop": _banner(6112582, "728x90"),
        "mobile": _banner(6116114, "300x100"),
    },
    "PLAY_SIDEBAR_AD_1": {
        "desktop": _banner(6112600, "300x500"),
        "mobile": _banner(6112606, "300x250"),
    },
    "PLAY_BOTTOM_AD_1": {
        "desktop": _banner(6112602, "300x250"),
        "mobile": _banner(6112604, "300x250"),
    },
    "PLAY_BOTTOM_AD_2": {"desktop": _banner(6116104, "300x250")},
    "PLAY_BOTTOM_AD_3": {"desktop": _banner(6116106, "300x250")},
}
