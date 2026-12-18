import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.validators import URLValidator
from dotenv import load_dotenv

from .ad_zones import (
    DEFAULT_HOME_ADS, DEFAULT_PAUSE_AD_VAST_URL, DEFAULT_PLAY_ADS, DEFAULT_POPUNDER_ZONE_ID, DEFAULT_PREROLL_VAST_URL,
    DEFAULT_VIDEO_SLIDER_ZONE_ID,
)
from .media_storage import media_origin, public_r2_storage_options, r2_storage_options, s3_storage_options


BASE_DIR = Path(__file__).resolve().parent.parent
env_file = ".env.production" if os.getenv("DJANGO_ENV") == "production" else ".env"
load_dotenv(BASE_DIR / env_file)


def required_env(name, legacy_name=None):
    value = os.getenv(name)
    if not value and legacy_name:
        value = os.getenv(legacy_name)
    if not value or not value.strip():
        raise ImproperlyConfigured(f"Define {name} en el entorno de SoplaX.")
    return value


def env_list(name, default=""):
    return [value.strip() for value in os.getenv(name, default).split(",") if value.strip()]


ENVIRONMENT = os.getenv("DJANGO_ENV", "production")
if ENVIRONMENT not in {"development", "production"}:
    raise ImproperlyConfigured("DJANGO_ENV debe ser development o production.")
DEVELOPMENT = ENVIRONMENT == "development"
DEBUG = DEVELOPMENT

# Visual protection is opt-out per browser; live advertising is opt-in locally.
SFW_ENABLED = os.getenv("SOPLAX_SFW_ENABLED", "1") == "1"
ADS_ENABLED = os.getenv("SOPLAX_ADS_ENABLED", "0" if DEVELOPMENT else "1") == "1"
DISPLAY_VIEWS_BOOST_ENABLED = os.getenv("SOPLAX_DISPLAY_VIEWS_BOOST", "0" if DEVELOPMENT else "1") == "1"

# Browser-side deterrents. Keep management and account recovery independent.
ACCESS_GATE_ENABLED = os.getenv("SOPLAX_ACCESS_GATE_ENABLED", "0" if DEVELOPMENT else "1") == "1"
DEVTOOLS_GUARD_ENABLED = os.getenv("SOPLAX_DEVTOOLS_GUARD_ENABLED", "0" if DEVELOPMENT else "1") == "1"

# Keep local development visits out of the production Analytics property.
GOOGLE_TAG_MANAGER_ENABLED = os.getenv("SOPLAX_GOOGLE_TAG_MANAGER_ENABLED", "0" if DEVELOPMENT else "1") == "1"
PRIVACY_CONTACT_EMAIL = os.getenv("SOPLAX_PRIVACY_CONTACT_EMAIL", "contact@soplax.com")

# Optional SEO integration settings (IndexNow key, public thumbnail origin, thin-content threshold).
_raw_indexnow_key = os.getenv("SOPLAX_INDEXNOW_KEY", "").strip()
INDEXNOW_KEY = _raw_indexnow_key if re.fullmatch(r"[A-Za-z0-9-]{8,128}", _raw_indexnow_key) else ""
SEO_CATEGORY_MIN_INDEXABLE_VIDEOS = max(1, int(os.getenv("SOPLAX_SEO_CATEGORY_MIN_VIDEOS", "2")))
SEO_POSITION_MIN_INDEXABLE_VIDEOS = max(1, int(os.getenv("SOPLAX_SEO_POSITION_MIN_VIDEOS", "2")))
# Umbral común de indexación de hubs (categorías, actores y estudios); ver app/seo/indexacion.py.
SEO_HUB_MIN_INDEXABLE_VIDEOS = max(1, int(os.getenv("SOPLAX_SEO_HUB_MIN_VIDEOS", "3")))
SEO_HUB_MIN_VIDEOS_CON_TEXTO = max(1, int(os.getenv("SOPLAX_SEO_HUB_MIN_VIDEOS_CON_TEXTO", "2")))
SEO_HUB_TEXTO_PROPIO_MIN = max(0, int(os.getenv("SOPLAX_SEO_HUB_TEXTO_PROPIO_MIN", "300")))
# Categorías cuyo nombre puede sugerir menores de edad: nunca se indexan ni se destacan.
SEO_CATEGORIAS_NO_INDEXABLES = tuple(
    slug.strip()
    for slug in os.getenv(
        "SOPLAX_SEO_CATEGORIAS_NO_INDEXABLES", "school,schoolgirl,schoolgirl-outfit,teen-18-22"
    ).split(",")
    if slug.strip()
)
PUBLIC_THUMBNAIL_BASE_URL = os.getenv("SOPLAX_PUBLIC_THUMBNAIL_BASE_URL", "").strip().rstrip("/")

# Un video deja de ser disfrutable si supera cualquiera de estos límites (ver app/video_jumps.py):
# cortes = saltos por segmentos perdidos + tramos congelados o mudos que no se pueden saltar.
VIDEO_CORTES_MAXIMOS = max(0, int(os.getenv("SOPLAX_VIDEO_CORTES_MAXIMOS", "10")))
VIDEO_PERDIDA_MAXIMA_PORCENTAJE = max(0.0, float(os.getenv("SOPLAX_VIDEO_PERDIDA_MAXIMA_PORCENTAJE", "5")))
VIDEO_CONGELADO_MAXIMO_SEGUNDOS = max(0.0, float(os.getenv("SOPLAX_VIDEO_CONGELADO_MAXIMO_SEGUNDOS", "20")))
PUBLIC_MEDIA_ORIGIN = ""
if PUBLIC_THUMBNAIL_BASE_URL:
    _thumb_url = urlsplit(PUBLIC_THUMBNAIL_BASE_URL)
    if (
        _thumb_url.scheme not in ({"http", "https"} if DEVELOPMENT else {"https"})
        or not _thumb_url.netloc
        or _thumb_url.username is not None
        or _thumb_url.path not in {"", "/"}
        or _thumb_url.query
        or _thumb_url.fragment
    ):
        raise ImproperlyConfigured("SOPLAX_PUBLIC_THUMBNAIL_BASE_URL debe ser una URL base válida sin ruta ni parámetros.")
    PUBLIC_MEDIA_ORIGIN = f"{_thumb_url.scheme}://{_thumb_url.netloc}"

PLAY_AD_PREVIEW = DEVELOPMENT and os.getenv("SOPLAX_PLAY_AD_PREVIEW") == "1"
PREROLL_VAST_URL = os.getenv("SOPLAX_PREROLL_VAST_URL", DEFAULT_PREROLL_VAST_URL)
PAUSE_AD_VAST_URL = os.getenv("SOPLAX_PAUSE_AD_VAST_URL", DEFAULT_PAUSE_AD_VAST_URL)
POPUNDER_ENABLED = os.getenv("SOPLAX_POPUNDER_ENABLED", "1") == "1"
POPUNDER_PREVIEW = DEVELOPMENT and os.getenv("SOPLAX_POPUNDER_PREVIEW", "1" if PLAY_AD_PREVIEW else "0") == "1"
POPUNDER_ZONE_ID = DEFAULT_POPUNDER_ZONE_ID
# 0 turns the Video Slider off.
try:
    VIDEO_SLIDER_ZONE_ID = max(0, int(os.getenv("SOPLAX_VIDEO_SLIDER_ZONE_ID", str(DEFAULT_VIDEO_SLIDER_ZONE_ID))))
except ValueError:
    VIDEO_SLIDER_ZONE_ID = 0
try:
    PLAY_ADS = json.loads(os.getenv("SOPLAX_PLAY_ADS", json.dumps(DEFAULT_PLAY_ADS)))
except (ValueError, RecursionError):
    PLAY_ADS = {}
if not isinstance(PLAY_ADS, dict):
    PLAY_ADS = {}
try:
    HOME_ADS = json.loads(os.getenv("SOPLAX_HOME_ADS", json.dumps(DEFAULT_HOME_ADS)))
except (ValueError, RecursionError):
    HOME_ADS = {}
if not isinstance(HOME_ADS, dict):
    HOME_ADS = {}

SECRET_KEY = required_env("DJANGO_SECRET_KEY")
if len(SECRET_KEY) < 50 or len(set(SECRET_KEY)) < 5 or SECRET_KEY.startswith("django-insecure-"):
    raise ImproperlyConfigured("DJANGO_SECRET_KEY debe ser una clave aleatoria de al menos 50 caracteres.")
SECRET_KEY_FALLBACKS = []

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]" if DEVELOPMENT else "")
if not ALLOWED_HOSTS or any(
    not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*|\[[0-9a-fA-F:]+\]", host)
    for host in ALLOWED_HOSTS
):
    raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS debe enumerar los dominios permitidos.")

PUBLIC_BASE_URL = os.getenv("DJANGO_PUBLIC_BASE_URL", "http://127.0.0.1:8000" if DEVELOPMENT else "")
try:
    public_url = urlsplit(PUBLIC_BASE_URL)
    URLValidator(schemes=["http", "https"] if DEVELOPMENT else ["https"])(PUBLIC_BASE_URL)
    public_host = f"[{public_url.hostname}]" if ":" in (public_url.hostname or "") else public_url.hostname
    if (
        public_host not in {host.lower() for host in ALLOWED_HOSTS}
        or public_url.username is not None
        or public_url.path not in {"", "/"}
        or public_url.query
        or public_url.fragment
    ):
        raise ValueError("Invalid public origin")
except (ValueError, ValidationError) as error:
    raise ImproperlyConfigured("DJANGO_PUBLIC_BASE_URL debe ser un origen permitido.") from error
PUBLIC_BASE_URL = f"{public_url.scheme}://{public_url.netloc}"
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

AUTH_USER_MODEL = "app.Usuario"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "home"
PASSWORD_RESET_TIMEOUT = 30 * 60
REGISTRATION_LINK_TIMEOUT = 30 * 60

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "app",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "app.consent.CookieConsentMiddleware",
    "app.middleware.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "app.middleware.SiteLanguageMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "app.sfw.SfwMiddleware",
    "app.access_gate.BrowserAccessMiddleware",
    "app.middleware.AuthThrottleMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "project.urls"
WSGI_APPLICATION = "project.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "app.access_gate.browser_access_context",
                "app.consent.cookie_consent_context",
                "app.sfw.sfw_context",
                "app.christmas.christmas_context",  # Temporal: se retira el 8 de enero de 2027.
            ],
        },
    },
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en"
PUBLIC_LANGUAGES = [("en", "English"), ("es", "Español")]
TIME_ZONE = "America/Bogota"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
DATA_UPLOAD_MAX_MEMORY_SIZE = 2_621_440
FILE_UPLOAD_MAX_MEMORY_SIZE = 2_621_440
MEDIA_ORIGIN = ""

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = not DEVELOPMENT
CSRF_COOKIE_SECURE = not DEVELOPMENT
SECURE_SSL_REDIRECT = not DEVELOPMENT
SECURE_HSTS_SECONDS = 0 if DEVELOPMENT else int(os.getenv("DJANGO_HSTS_SECONDS", "31536000"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEVELOPMENT and os.getenv("DJANGO_HSTS_INCLUDE_SUBDOMAINS") == "1"
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

TRUST_PROXY = not DEVELOPMENT and os.getenv("DJANGO_TRUST_PROXY") == "1"
if TRUST_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

RATELIMIT_IP_META_KEY = "app.middleware.client_ip"
RATELIMIT_FAIL_OPEN = False

if DEVELOPMENT:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.getenv("DJANGO_SQLITE_PATH") or BASE_DIR / "db.sqlite3",
        }
    }
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
    DEFAULT_FROM_EMAIL = "soplax@localhost"
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": required_env("DB_NAME"),
            "USER": required_env("DB_USER", "DB_NAME"),
            "PASSWORD": required_env("DB_PASSWORD"),
            "HOST": required_env("DB_HOST"),
            "PORT": os.getenv("DB_PORT", "5432"),
            "CONN_MAX_AGE": int(os.getenv("DB_CONN_MAX_AGE", "60")),
            "CONN_HEALTH_CHECKS": True,
            "OPTIONS": {},
        }
    }
    if db_ssl_ca := os.getenv("DB_SSL_CA"):
        DATABASES["default"]["OPTIONS"].update(sslmode="verify-full", sslrootcert=db_ssl_ca)

# The public search uses full-text search and trigrams on PostgreSQL; DJANGO_DEV_DB=postgres
# runs development and tests against a local PostgreSQL instead of SQLite to exercise that path.
if DEVELOPMENT and os.getenv("DJANGO_DEV_DB") == "postgres":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": required_env("DB_NAME"),
            "USER": required_env("DB_USER", "DB_NAME"),
            "PASSWORD": required_env("DB_PASSWORD"),
            "HOST": os.getenv("DB_HOST", "127.0.0.1"),
            "PORT": os.getenv("DB_PORT", "5432"),
        }
    }

MEDIA_STORAGE_PROVIDER = os.getenv("SOPLAX_MEDIA_STORAGE", "s3")
if MEDIA_STORAGE_PROVIDER not in {"s3", "r2"}:
    raise ImproperlyConfigured("SOPLAX_MEDIA_STORAGE debe ser s3 o r2.")

if not DEVELOPMENT or os.getenv("DJANGO_USE_S3") == "1" or MEDIA_STORAGE_PROVIDER == "r2":
    INSTALLED_APPS.append("storages")
    media_options = r2_storage_options() if MEDIA_STORAGE_PROVIDER == "r2" else s3_storage_options()
    MEDIA_ORIGIN = media_origin(media_options)
    STORAGES = {
        "default": {
            "BACKEND": "storages.backends.s3.S3Storage",
            "OPTIONS": media_options,
        },
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    if PUBLIC_THUMBNAIL_BASE_URL and os.getenv("R2_PUBLIC_MEDIA_BUCKET_NAME", "").strip():
        STORAGES["public_media"] = {
            "BACKEND": "storages.backends.s3.S3Storage",
            "OPTIONS": public_r2_storage_options(public_base_url=PUBLIC_THUMBNAIL_BASE_URL),
        }

if not DEVELOPMENT:
    INSTALLED_APPS += ["django_ratelimit", "django_rq"]
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = required_env("EMAIL_HOST", "STMPURL")
    EMAIL_HOST_USER = required_env("EMAIL_HOST_USER", "SENDER_EMAIL_ADDRESS")
    EMAIL_HOST_PASSWORD = required_env("EMAIL_HOST_PASSWORD", "EMAIL_PASSWORD")
    EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
    EMAIL_USE_TLS = True
    EMAIL_TIMEOUT = 8
    DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL") or EMAIL_HOST_USER

    redis_url = required_env("REDIS_URL")
    CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": redis_url,
            "KEY_PREFIX": "soplax",
            "OPTIONS": {
                "SERIALIZER": "django_redis.serializers.json.JSONSerializer",
                "SOCKET_CONNECT_TIMEOUT": 2,
                "SOCKET_TIMEOUT": 2,
            },
        },
    }
    RQ_QUEUES = {
        "account_mail": {
            "URL": redis_url,
            "SERIALIZER": "rq.serializers.JSONSerializer",
            "DEFAULT_TIMEOUT": 20,
        },
        "video_previews": {
            "URL": redis_url,
            "SERIALIZER": "rq.serializers.JSONSerializer",
            "DEFAULT_TIMEOUT": 360,
        },
    }
