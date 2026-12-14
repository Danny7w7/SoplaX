"""Google Analytics stays off until a current, explicit browser preference exists."""

import re
import time
from dataclasses import dataclass

from django.utils.cache import patch_vary_headers


COOKIE_NAME = "soplax_consent"
CONSENT_VERSION = 2
CONSENT_MAX_AGE = 180 * 24 * 60 * 60
COOKIE_PATTERN = re.compile(rf"v{CONSENT_VERSION}\.(\d{{10}})\.([01])", re.ASCII)


@dataclass(frozen=True)
class CookiePreferences:
    analytics: bool = False
    saved_at: int | None = None

    @property
    def decided(self):
        return self.saved_at is not None


def parse_preferences(value, *, now=None):
    match = COOKIE_PATTERN.fullmatch(value or "")
    if not match:
        return CookiePreferences()
    saved_at, analytics = match.groups()
    saved_at = int(saved_at)
    now = time.time() if now is None else now
    if not 0 <= now - saved_at < CONSENT_MAX_AGE:
        return CookiePreferences()
    return CookiePreferences(analytics == "1", saved_at)


def preferences_for(request):
    return getattr(request, "cookie_preferences", None) or parse_preferences(request.COOKIES.get(COOKIE_NAME))


class CookieConsentMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.cookie_preferences = parse_preferences(request.COOKIES.get(COOKIE_NAME))
        response = self.get_response(request)
        if response.headers.get("Content-Type", "").startswith("text/html"):
            patch_vary_headers(response, ("Cookie",))
        return response


def cookie_consent_context(request):
    return {
        "cookie_preferences": preferences_for(request),
        "cookie_consent_ui": not request.path.startswith(("/admin/", "/ads/")),
        "cookie_consent_name": COOKIE_NAME,
        "cookie_consent_version": CONSENT_VERSION,
        "cookie_consent_max_age": CONSENT_MAX_AGE,
    }
