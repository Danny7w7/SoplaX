from django.conf import settings

from .sfw import intrusive_ads_allowed


def popunder_configuration(request, *, has_videos, search):
    if (
        not intrusive_ads_allowed(request)
        or not settings.POPUNDER_ENABLED
        or settings.POPUNDER_PREVIEW
        or not has_videos
        or search
    ):
        return None
    return {"zone_id": settings.POPUNDER_ZONE_ID, "period_minutes": 30, "trigger_class": "soplax-popunder-trigger"}
