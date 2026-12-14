"""The advertising document has its own network policy; content pages stay restricted."""

from django.conf import settings
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_safe

from .play_ads import embed_origin
from .sfw import ads_allowed


def preroll_enabled(request=None):
    return ads_allowed(request) and bool(embed_origin(settings.PREROLL_VAST_URL)) and not settings.PLAY_AD_PREVIEW


@require_safe
@xframe_options_sameorigin
def preroll_ad(request):
    if not preroll_enabled(request):
        raise Http404
    response = render(request, "ads/preroll.html", {"vast_url": settings.PREROLL_VAST_URL})
    response.headers["X-Robots-Tag"] = "noindex, nofollow, nosnippet"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response
