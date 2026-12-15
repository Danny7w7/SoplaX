"""Browser-local visual protection for development and active staff."""

from django.conf import settings
from django.http import HttpResponseBadRequest, HttpResponseForbidden, HttpResponseRedirect
from django.urls import reverse
from django.utils.cache import patch_cache_control, patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST


COOKIE_NAME = "soplax_sfw"
COOKIE_MAX_AGE = 365 * 24 * 60 * 60


def sfw_available(request):
    user = getattr(request, "user", None)
    return settings.SFW_ENABLED and (
        settings.DEVELOPMENT
        or bool(user and user.is_authenticated and user.is_active and user.is_staff)
    )


def sfw_active(request):
    # Missing or malformed preferences always start protected.
    return sfw_available(request) and request.COOKIES.get(COOKIE_NAME) != "0"


def ads_allowed(request=None):
    return settings.ADS_ENABLED and (request is None or not sfw_active(request))


def is_member(request=None):
    user = getattr(request, "user", None)
    return bool(user and user.is_authenticated and user.is_active)


def intrusive_ads_allowed(request=None):
    """Popunder, Video Slider and Pause Ad stay off for signed-in active accounts."""
    return ads_allowed(request) and not is_member(request)


class SfwMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.sfw_available = sfw_available(request)
        request.sfw_active = sfw_active(request)
        response = self.get_response(request)
        if response.headers.get("Content-Type", "").startswith("text/html"):
            patch_vary_headers(response, ("Cookie",))
            patch_cache_control(response, private=True, no_store=True)
        return response


def sfw_context(request):
    return {"sfw_available": sfw_available(request), "sfw_active": sfw_active(request)}


@require_POST
def set_sfw(request):
    if not sfw_available(request):
        return HttpResponseForbidden(_("SFW mode is unavailable."))
    enabled = request.POST.get("enabled")
    if enabled not in {"0", "1"}:
        return HttpResponseBadRequest(_("Choose enabled=0 or enabled=1."))
    target = request.POST.get("next", "").strip()
    if not url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        target = reverse("home")
    response = HttpResponseRedirect(target, status=303)
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        COOKIE_NAME, enabled, max_age=COOKIE_MAX_AGE,
        secure=not settings.DEVELOPMENT, httponly=True, samesite="Lax",
    )
    return response
