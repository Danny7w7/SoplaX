"""ExoClick Video Slider, isolated in a sandboxed frame.

ExoClick only serves this format through its ad-provider.js. The page never
runs that script: a local document loads it inside a frame without
allow-same-origin, so it cannot read SoplaX's DOM, cookies or storage, nor
navigate the page. The page decides where and how often the frame appears.
"""

from django.conf import settings
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_safe

from .sfw import intrusive_ads_allowed

PERIOD_MINUTES = 30


def video_slider_enabled(request=None):
    return intrusive_ads_allowed(request) and settings.VIDEO_SLIDER_ZONE_ID > 0 and not settings.PLAY_AD_PREVIEW


def video_slider_configuration(request, *, has_videos, search=False):
    if not has_videos or search or not video_slider_enabled(request):
        return None
    return {"frame_url": reverse("video_slider_ad"), "period_minutes": PERIOD_MINUTES}


@require_safe
@xframe_options_sameorigin
def video_slider_ad(request):
    if not video_slider_enabled(request):
        raise Http404
    response = render(request, "ads/video_slider.html", {"zone_id": settings.VIDEO_SLIDER_ZONE_ID})
    response.headers["X-Robots-Tag"] = "noindex, nofollow, nosnippet"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response
