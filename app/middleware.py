from ipaddress import ip_address

from django.conf import settings
from django.shortcuts import render
from django.utils.cache import patch_cache_control
from django_ratelimit.core import is_ratelimited
from redis.exceptions import RedisError


def client_ip(request):
    address = request.META.get("REMOTE_ADDR", "")
    if settings.TRUST_PROXY:
        try:
            return str(ip_address(request.META.get("HTTP_X_REAL_IP", "")))
        except ValueError:
            pass
    return address


def auth_service_unavailable():
    response = render(None, "503.html", status=503)
    response.headers["Cache-Control"] = "no-store"
    return response


class AuthThrottleMiddleware:
    rates = {
        "login": "10/m",
        "admin:login": "10/m",
        "register": "5/15m",
        "recover": "5/15m",
        "register_confirm": "10/m",
        "password_reset_confirm": "10/m",
    }

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        route = request.resolver_match.view_name
        rate = self.rates.get(route)
        if request.method != "POST" or rate is None:
            return None
        try:
            limited = is_ratelimited(request, group=route, key="ip", rate=rate, increment=True)
        except RedisError:
            return auth_service_unavailable()
        if limited:
            response = render(None, "429.html", status=429)
            response.headers["Cache-Control"] = "no-store"
            return response
        return None


class ContentSecurityPolicyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        media = f" {settings.MEDIA_ORIGIN}" if settings.MEDIA_ORIGIN else ""
        self.policy = "; ".join(
            [
                "default-src 'self'",
                "script-src 'self'",
                "style-src 'self' 'unsafe-inline'",
                "font-src 'self'",
                f"img-src 'self' data:{media}",
                f"media-src 'self'{media}",
                "base-uri 'none'",
                "object-src 'none'",
                "frame-ancestors 'none'",
                "form-action 'self'",
            ]
        )

    def __call__(self, request):
        response = self.get_response(request)
        if response.headers.get("Content-Type", "").split(";", 1)[0] == "text/html":
            frame_sources = "'none'"
            # Browser access checks may test the current advertising network
            # using an anonymous HEAD. No external script/creative is loaded.
            connect_sources = "'self'"
            if getattr(request, "popunder_enabled", False):
                connect_sources += " https://s.pemsrv.com"
                response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
            if getattr(request, "browser_access_guard", {}).get("ad_check"):
                connect_sources += " https://a.magsrv.com"
            route = request.resolver_match
            if response.status_code == 200 and route and route.view_name in {"preroll_ad", "pause_ad"}:
                # Wrappers, creatives and tracking pixels come from varying advertisers.
                # Only this local document permits them; remote scripts never run.
                response.headers["Content-Security-Policy"] = "; ".join([
                    "default-src 'none'", "script-src 'self'", "style-src 'self'",
                    "font-src 'self'", "connect-src https:",
                    "media-src https:" if route.view_name == "preroll_ad" else "media-src 'none'",
                    "img-src https:", "frame-src 'none'", "frame-ancestors 'self'",
                    "base-uri 'none'", "object-src 'none'", "form-action 'none'",
                ])
                patch_cache_control(response, private=True, no_store=True)
                return response
            if response.status_code == 200 and route and route.view_name in {"home", "video_detail"}:
                origins = getattr(request, "ad_frame_origins", ())
                if origins:
                    frame_sources = " ".join(origins)
                if getattr(request, "preroll_enabled", False) or getattr(request, "pause_ad_enabled", False):
                    frame_sources = "'self'" + (f" {frame_sources}" if origins else "")
            response.headers["Content-Security-Policy"] = f"{self.policy}; frame-src {frame_sources}; connect-src {connect_sources}"
            patch_cache_control(response, private=True, no_store=True)
        return response
