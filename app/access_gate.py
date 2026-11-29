"""Lightweight browser checks. These are deterrents, never media authorization.

The public views are not called until a short-lived signed grant is present.
There are no persistent challenges, cache entries, creative requests or jobs.
"""

import json
from secrets import token_urlsafe

from django.conf import settings
from django.core import signing
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import patch_cache_control, patch_vary_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

from .models import Videos


COOKIE_NAME = "soplax_access_ok"
GRANT_SALT = "soplax.browser-grant.v1"
CHALLENGE_SALT = "soplax.browser-challenge.v1"
GRANT_AGE = 10 * 60
CHALLENGE_AGE = 5 * 60
# HEAD only, without credentials, referrer, scripts or an impression/zone ID.
# Opera can block the advertising network while allowing first-party bait.
AD_NETWORK_PROBE_URL = "https://a.magsrv.com/"


def _staff_exempt(request):
    user = request.user
    return user.is_authenticated and user.is_active and user.is_staff


def _public_route(request, view_func):
    route = request.resolver_match
    return route.view_name in {"home", "video_detail", "play", "redirect"} or (
        view_func.__module__ == "app.views" and view_func.__name__ == "play_"
    )


def _challenge():
    return signing.dumps({"v": 1, "nonce": token_urlsafe(12)}, salt=CHALLENGE_SALT)


def _has_grant(request):
    try:
        grant = signing.loads(request.COOKIES.get(COOKIE_NAME, ""), salt=GRANT_SALT, max_age=GRANT_AGE)
    except signing.BadSignature:
        return False
    return grant == {"v": 1, "checked": True}


def _shell_metadata(request, view_kwargs):
    metadata = {
        "title": "SoplaX",
        "description": "SoplaX: entretenimiento para adultos en streaming.",
        "canonical_url": f"{settings.PUBLIC_BASE_URL}{reverse('home')}",
        "noindex": False,
    }
    if "id" in view_kwargs:
        # Only public text is selected; do not instantiate FileFields or sign,
        # open or fetch any stored media to build the preflight response.
        video = Videos.objects.filter(pk=view_kwargs["id"]).values("nombre", "descripcion").first()
        if video is None:
            del request.browser_access_guard
            raise Http404("Este video no existe.")
        canonical_path = Videos(pk=view_kwargs["id"], nombre=video["nombre"]).get_absolute_url()
        metadata.update(
            title=f"{video['nombre']} · SoplaX",
            description=video["descripcion"],
            canonical_url=f"{settings.PUBLIC_BASE_URL}{canonical_path}",
        )
    elif request.resolver_match.view_name == "home":
        query = request.GET.get("search", "").strip()[:100]
        if query:
            metadata.update(title=f"{query} · SoplaX", canonical_url="", noindex=True)
        else:
            try:
                page = int(request.GET.get("page", 1))
                if page < 1:
                    raise ValueError
            except ValueError as error:
                del request.browser_access_guard
                raise Http404("Esta página del catálogo no existe.") from error
            if page != 1:
                metadata["canonical_url"] += f"?page={page}"
    return {"access_metadata": metadata}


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
            "challenge": _challenge() if ad_check else "",
            "verify_url": reverse("browser_access_verify"),
            "home_url": reverse("home"),
            "network_probe_url": AD_NETWORK_PROBE_URL,
        }
        if ad_check and not _has_grant(request):
            if request.method not in {"GET", "HEAD"}:
                return JsonResponse({"error": "Comprueba el acceso desde el navegador."}, status=403)
            return render(request, "access_check.html", _shell_metadata(request, view_kwargs))
        return None


def browser_access_context(request):
    return {"browser_access_guard": getattr(request, "browser_access_guard", None)}


@require_POST
@never_cache
@csrf_protect
def verify_browser_access(request):
    if not settings.ACCESS_GATE_ENABLED:
        return JsonResponse({"error": "La comprobación no está habilitada."}, status=404)
    try:
        if len(request.body) > 2048:
            raise ValueError
        data = json.loads(request.body)
        allowed = data["allowed"]
        if type(allowed) is not bool:
            raise ValueError
        # Revocation grants no privilege and remains possible on a long-open
        # page. CSRF is still mandatory for either operation.
        if allowed:
            if not isinstance(data["challenge"], str):
                raise ValueError
            challenge = signing.loads(data["challenge"], salt=CHALLENGE_SALT, max_age=CHALLENGE_AGE)
            if not isinstance(challenge, dict) or challenge.get("v") != 1 or not challenge.get("nonce"):
                raise ValueError
    except (signing.BadSignature, ValueError, TypeError, KeyError):
        return JsonResponse({"error": "La comprobación caducó. Recarga la página para repetirla."}, status=400)
    response = HttpResponse(status=204)
    if allowed:
        grant = signing.dumps({"v": 1, "checked": True}, salt=GRANT_SALT)
        response.set_cookie(
            COOKIE_NAME,
            grant,
            max_age=GRANT_AGE,
            secure=settings.SESSION_COOKIE_SECURE,
            httponly=True,
            samesite="Lax",
        )
    else:
        response.delete_cookie(COOKIE_NAME, samesite="Lax")
    patch_vary_headers(response, ("Cookie",))
    return response
