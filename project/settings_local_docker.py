"""Local Docker development with its own SQLite database and media directory."""
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .settings import *


if not DEVELOPMENT:
    raise ImproperlyConfigured("El entorno Docker local requiere DJANGO_ENV=development.")

ROOT_URLCONF = "project.urls_docker"
MEDIA_ROOT = Path("/data/media")
SESSION_COOKIE_NAME = "soplax_local_session"
CSRF_COOKIE_NAME = "soplax_local_csrftoken"
