"""Configure asynchronous browser checks without withholding public HTML."""

from django.conf import settings
from django.urls import reverse
from django.utils.cache import patch_cache_control, patch_vary_headers
from urllib.parse import urlsplit


# HEAD probes only: no creatives, zone IDs, cookies or external scripts.
AD_NETWORK_PROBES = ("https://a.magsrv.com/", "https://ads.trafficjunky.net/")
NETWORK_CONTROLS = ("https://www.gstatic.com/generate_204", "https://cdnjs.cloudflare.com/")
PROBE_CONNECT_ORIGINS = tuple(
    f"{urlsplit(url).scheme}://{urlsplit(url).netloc}"
    for url in (*AD_NETWORK_PROBES, *NETWORK_CONTROLS)
)


def _staff_exempt(request):
    user = request.user
    return user.is_authenticated and user.is_active and user.is_staff


def _public_route(request, view_func):
    route = request.resolver_match
    return route.view_name in {"home", "video_detail", "play", "redirect"} or (
        view_func.__module__ == "app.views" and view_func.__name__ == "play_"
    )


class BrowserAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if getattr(request, "browser_access_guard", None):
            patch_cache_control(response, private=True, no_store=True)
            patch_vary_headers(response, ("Cookie",))
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        # Auth, recovery, administration, health, robots, sitemaps and static/media
        # routes never become dependent on a browser advertising check.
        if not _public_route(request, view_func) or _staff_exempt(request):
            return None
        ad_check = settings.ACCESS_GATE_ENABLED
        devtools = settings.DEVTOOLS_GUARD_ENABLED and view_func.__name__ == "play_"
        if not ad_check and not devtools:
            return None
        request.browser_access_guard = {
            "ad_check": ad_check,
            "devtools": devtools,
            "home_url": reverse("home"),
            "network_urls": AD_NETWORK_PROBES if ad_check else (),
            "network_controls": NETWORK_CONTROLS if ad_check else (),
        }
        # Always run the public view, including on first entry and with old,
        # missing or invalid cookies. The modal is a client-side deterrent.
        return None


def browser_access_context(request):
    return {"browser_access_guard": getattr(request, "browser_access_guard", None)}
