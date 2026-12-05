import time

from ..consent import COOKIE_NAME


def consent_value(*, analytics=True, saved_at=None):
    saved_at = int(time.time()) if saved_at is None else saved_at
    return f"v2.{saved_at}.{int(analytics)}"


class AnalyticsConsentMixin:
    """Analytics integration tests run after an explicit Analytics choice."""

    def setUp(self):
        super().setUp()
        self.client.cookies[COOKIE_NAME] = consent_value()
