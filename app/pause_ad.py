from django.conf import settings
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_safe

from .play_ads import embed_origin
from .sfw import intrusive_ads_allowed


def pause_ad_enabled(request=None):
    return intrusive_ads_allowed(request) and bool(embed_origin(settings.PAUSE_AD_VAST_URL)) and not settings.PLAY_AD_PREVIEW


@require_safe
@xframe_options_sameorigin
def pause_ad(request):
    if not pause_ad_enabled(request):
        raise Http404
    response = render(request, "ads/pause.html", {"vast_url": settings.PAUSE_AD_VAST_URL})
    response.headers["X-Robots-Tag"] = "noindex, nofollow, nosnippet"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response
