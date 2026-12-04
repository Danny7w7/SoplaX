from django.conf import settings
from django.shortcuts import render
from django.views.decorators.http import require_safe
from .seo.metadata import resolve
from .seo.reports import page_context


@require_safe
def privacy_policy(request):
    return render(request, "privacy.html", {
        "privacy_contact_email": settings.PRIVACY_CONTACT_EMAIL,
        "seo": resolve(page_context("privacy", language=request.LANGUAGE_CODE)),
    })
