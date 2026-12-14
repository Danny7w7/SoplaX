from ipaddress import ip_address

from django.conf import settings
from django.shortcuts import render
from django.utils.cache import patch_cache_control
from django.utils.translation import override
from django_ratelimit.core import is_ratelimited
from redis.exceptions import RedisError

from .access_gate import PROBE_CONNECT_ORIGINS
from .consent import preferences_for

CLOUDFLARE_BEACON_SCRIPT = "https://static.cloudflareinsights.com"
CLOUDFLARE_BEACON_REPORT = "https://cloudflareinsights.com"


class SiteLanguageMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.languages = dict(settings.PUBLIC_LANGUAGES)

    def __call__(self, request):
        prefix = request.path_info.split("/", 2)[1]
        # The URL determines the language so a shared link always reads the same way.
        language = prefix if prefix in self.languages else settings.LANGUAGE_CODE
        request.LANGUAGE_CODE = language
        with override(language):
            response = self.get_response(request)
        response.headers.setdefault("Content-Language", language)
        return response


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
        origins = []
        if settings.MEDIA_ORIGIN:
            origins.append(settings.MEDIA_ORIGIN)
        public_origin = getattr(settings, "PUBLIC_MEDIA_ORIGIN", "")
        if public_origin and public_origin not in origins:
            origins.append(public_origin)
        media = f" {' '.join(origins)}" if origins else ""
        self.image_sources = f"'self' data:{media}"
        self.policy = "; ".join(
            [
                "default-src 'self'",
                "style-src 'self' 'unsafe-inline'",
                "font-src 'self'",
                f"media-src 'self'{media}",
                "base-uri 'none'",
                "object-src 'none'",
                "frame-ancestors 'none'",
                "form-action 'self'",
            ]
        )

    PUBLIC_ANALYTICS_ROUTES = frozenset({
        "home",
        "video_detail",
        "popular_videos",
        "latest_videos",
        "categories_index",
        "category_detail",
        "actors_index",
        "actor_detail",
        "studios_index",
        "studio_detail",
    })

    def process_view(self, request, view_func, view_args, view_kwargs):
        # Account URLs can contain recovery tokens; only measure public content.
        route = request.resolver_match
        request.google_tag_manager_enabled = (
            settings.GOOGLE_TAG_MANAGER_ENABLED
            and route is not None
            and route.view_name in self.PUBLIC_ANALYTICS_ROUTES
            and not request.user.is_staff
            and preferences_for(request).analytics
        )

    def __call__(self, request):
        response = self.get_response(request)
        if response.headers.get("Content-Type", "").split(";", 1)[0] == "text/html":
            # Cloudflare injects its cookieless Web Analytics beacon at the edge.
            script_sources = f"'self' {CLOUDFLARE_BEACON_SCRIPT}"
            image_sources = self.image_sources
            frame_sources = "'none'"
            connect_sources = f"'self' {CLOUDFLARE_BEACON_REPORT}"
            if getattr(request, "browser_access_guard", {}).get("ad_check"):
                connect_sources += " " + " ".join(PROBE_CONNECT_ORIGINS)
            if getattr(request, "popunder_enabled", False):
                connect_sources += " https://s.pemsrv.com"
                response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
            route = request.resolver_match
            ad_route = route.view_name.removeprefix("legacy_") if route else ""
            if response.status_code == 200 and ad_route in {"preroll_ad", "pause_ad"}:
                # Wrappers, creatives and tracking pixels come from varying advertisers.
                # Only this local document permits them; remote scripts never run.
                response.headers["Content-Security-Policy"] = "; ".join([
                    "default-src 'none'", "script-src 'self'", "style-src 'self'",
                    "font-src 'self'", "connect-src https:",
                    "media-src https:" if ad_route == "preroll_ad" else "media-src 'none'",
                    "img-src https:", "frame-src 'none'", "frame-ancestors 'self'",
                    "base-uri 'none'", "object-src 'none'", "form-action 'none'",
                ])
                patch_cache_control(response, private=True, no_store=True)
                return response
            if response.status_code == 200 and ad_route == "video_slider_ad":
                # ExoClick's ad-provider.js and whatever it pulls in run only here. The page
                # embeds this document in a sandbox without allow-same-origin or top
                # navigation, which is what keeps it away from SoplaX.
                response.headers["Content-Security-Policy"] = "; ".join([
                    "default-src 'none'", "script-src 'self' https: 'unsafe-inline' 'unsafe-eval'",
                    "style-src 'self' https: 'unsafe-inline'", "font-src https: data:",
                    "img-src https: data: blob:", "media-src https: blob:", "connect-src https:",
                    "frame-src https:", "frame-ancestors 'self'",
                    "base-uri 'none'", "object-src 'none'", "form-action 'none'",
                ])
                patch_cache_control(response, private=True, no_store=True)
                return response
            if response.status_code == 200 and route and route.view_name in {"home", "video_detail", "popular_videos", "latest_videos"}:
                origins = getattr(request, "ad_frame_origins", ())
                if origins:
                    frame_sources = " ".join(origins)
                if (
                    getattr(request, "preroll_enabled", False)
                    or getattr(request, "pause_ad_enabled", False)
                    or getattr(request, "video_slider_enabled", False)
                ):
                    frame_sources = "'self'" + (f" {frame_sources}" if origins else "")
            if getattr(request, "google_tag_manager_enabled", False):
                script_sources += " https://www.googletagmanager.com"
                image_sources += " https://www.googletagmanager.com https://*.google-analytics.com"
                connect_sources += " https://www.googletagmanager.com https://*.google-analytics.com https://*.google.com"
                frame_sources = (
                    ("" if frame_sources == "'none'" else frame_sources + " ")
                    + "https://www.googletagmanager.com"
                )
            response.headers["Content-Security-Policy"] = (
                f"{self.policy}; script-src {script_sources}; img-src {image_sources}; "
                f"frame-src {frame_sources}; connect-src {connect_sources}"
            )
            patch_cache_control(response, private=True, no_store=True)
        return response
