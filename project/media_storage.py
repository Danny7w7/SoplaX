"""Private S3/R2 media configuration, also shared by the migration command."""
import os
import re
from urllib.parse import urlsplit

from botocore.config import Config
from django.core.exceptions import ImproperlyConfigured


PRIVATE_OPTIONS = {
    "signature_version": "s3v4",
    "default_acl": None,
    "file_overwrite": False,
    "querystring_auth": True,
    "querystring_expire": 3600,
}
PUBLIC_MEDIA_CACHE_CONTROL = "public, max-age=31536000, immutable"


def required(environ, name):
    value = environ.get(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"Define {name} en el entorno de SoplaX.")
    return value


def bucket_name(environ, variable):
    bucket = required(environ, variable)
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
        raise ImproperlyConfigured(f"Configura un nombre de bucket válido en {variable}.")
    return bucket


def s3_storage_options(environ=None):
    environ = os.environ if environ is None else environ
    bucket = bucket_name(environ, "AWS_STORAGE_BUCKET_NAME")
    region = required(environ, "AWS_S3_REGION_NAME")
    if not re.fullmatch(r"[a-z]+(?:-[a-z0-9]+)+-\d+", region):
        raise ImproperlyConfigured("Configura una región válida de Amazon S3 en AWS_S3_REGION_NAME.")
    domain = "amazonaws.com.cn" if region.startswith("cn-") else "amazonaws.com"
    return {
        **PRIVATE_OPTIONS,
        "bucket_name": bucket,
        "region_name": region,
        "endpoint_url": f"https://s3.{region}.{domain}",
        "addressing_style": "path" if "." in bucket else "virtual",
    }


def r2_storage_options(environ=None):
    environ = os.environ if environ is None else environ
    endpoint = required(environ, "R2_ENDPOINT_URL").rstrip("/")
    # A bucket URL is not an API endpoint. Reject credentials, ports and paths.
    if not re.fullmatch(
        r"https://[0-9a-f]{32}(?:\.(?:eu|fedramp))?\.r2\.cloudflarestorage\.com", endpoint,
    ):
        raise ImproperlyConfigured("R2_ENDPOINT_URL debe ser el endpoint HTTPS de R2, sin /bucket ni parámetros.")
    return {
        **PRIVATE_OPTIONS,
        "bucket_name": bucket_name(environ, "R2_BUCKET_NAME"),
        "region_name": "auto",
        "endpoint_url": endpoint,
        "addressing_style": "path",
        "access_key": required(environ, "R2_ACCESS_KEY_ID"),
        "secret_key": required(environ, "R2_SECRET_ACCESS_KEY"),
        # Do not reuse an AWS session, CloudFront domain or key prefix for R2.
        # None omits X-Amz-Security-Token entirely. An empty string signs an
        # empty query parameter, which R2 rejects with InvalidArgument.
        "security_token": None,
        "session_profile": None,
        "custom_domain": None,
        "location": "",
        "client_config": Config(
            signature_version="s3v4", s3={"addressing_style": "path"},
            request_checksum_calculation="when_required", response_checksum_validation="when_required",
        ),
    }


def public_r2_storage_options(environ=None, *, public_base_url=""):
    environ = os.environ if environ is None else environ
    endpoint = (environ.get("R2_PUBLIC_MEDIA_ENDPOINT_URL") or required(environ, "R2_ENDPOINT_URL")).strip().rstrip("/")
    if not re.fullmatch(
        r"https://[0-9a-f]{32}(?:\.(?:eu|fedramp))?\.r2\.cloudflarestorage\.com", endpoint,
    ):
        raise ImproperlyConfigured("R2_ENDPOINT_URL debe ser el endpoint HTTPS de R2, sin /bucket ni parámetros.")
    access_key = (environ.get("R2_PUBLIC_MEDIA_ACCESS_KEY_ID") or required(environ, "R2_ACCESS_KEY_ID")).strip()
    secret_key = (environ.get("R2_PUBLIC_MEDIA_SECRET_ACCESS_KEY") or required(environ, "R2_SECRET_ACCESS_KEY")).strip()
    if not access_key or not secret_key:
        raise ImproperlyConfigured("Configura credenciales R2 válidas para el bucket público de medios.")
    options = {
        "signature_version": "s3v4",
        "default_acl": None,
        "file_overwrite": False,
        "querystring_auth": False,
        "bucket_name": bucket_name(environ, "R2_PUBLIC_MEDIA_BUCKET_NAME"),
        "region_name": "auto",
        "endpoint_url": endpoint,
        "addressing_style": "path",
        "access_key": access_key,
        "secret_key": secret_key,
        "security_token": None,
        "session_profile": None,
        "location": "",
        "object_parameters": {"CacheControl": PUBLIC_MEDIA_CACHE_CONTROL},
        "client_config": Config(
            signature_version="s3v4", s3={"addressing_style": "path"},
            request_checksum_calculation="when_required", response_checksum_validation="when_required",
        ),
    }
    if public_base_url:
        parsed = urlsplit(public_base_url)
        options["custom_domain"] = parsed.netloc
        options["url_protocol"] = f"{parsed.scheme}:"
    else:
        options["custom_domain"] = None
    return options


def media_origin(options):
    endpoint = urlsplit(options["endpoint_url"])
    host = endpoint.netloc
    if options["addressing_style"] == "virtual":
        host = f'{options["bucket_name"]}.{host}'
    return f"{endpoint.scheme}://{host}"
