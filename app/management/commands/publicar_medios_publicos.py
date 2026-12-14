"""Copy thumbnails and short previews from the private media bucket to the public R2 CDN bucket."""
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import PurePosixPath
import re
from tempfile import TemporaryFile

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError

from project.media_storage import (
    PUBLIC_MEDIA_CACHE_CONTROL,
    public_r2_storage_options,
    r2_storage_options,
    s3_storage_options,
)


PART_SIZE = 16 * 1024 * 1024
READ_SIZE = 1024 * 1024
SOURCE_MARKER = "soplax-public-source"
HASH_MARKER = "soplax-public-sha256"
ALLOWED_PREFIXES = ("upload/Miniaturas/", "upload/previews/")
CONTENT_TYPES = {
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".mp4": "video/mp4",
}


def is_allowed_public_key(key):
    if not key or "\\" in key or ".." in key.split("/"):
        return False
    return key.startswith(ALLOWED_PREFIXES)


def resolve_content_type(key, source_head):
    suffix = PurePosixPath(key).suffix.lower()
    if suffix in CONTENT_TYPES:
        return CONTENT_TYPES[suffix]
    return source_head.get("ContentType") or "application/octet-stream"


def create_clients():
    provider = os.getenv("SOPLAX_MEDIA_STORAGE", "s3").strip()
    if provider == "r2":
        source = r2_storage_options()
        source_client = boto3.Session(
            aws_access_key_id=source["access_key"],
            aws_secret_access_key=source["secret_key"],
            aws_session_token=None,
        ).client("s3", region_name="auto", endpoint_url=source["endpoint_url"], config=source["client_config"])
    else:
        source = s3_storage_options()
        source_client = boto3.Session().client(
            "s3",
            region_name=source["region_name"],
            endpoint_url=source["endpoint_url"],
            config=Config(signature_version="s3v4", s3={"addressing_style": source["addressing_style"]}),
        )

    target = public_r2_storage_options()
    if target["bucket_name"] == source["bucket_name"] and target["endpoint_url"] == source["endpoint_url"]:
        raise CommandError("El bucket público CDN debe ser un bucket distinto al bucket privado de videos.")

    target_client = boto3.Session(
        aws_access_key_id=target["access_key"],
        aws_secret_access_key=target["secret_key"],
        aws_session_token=None,
    ).client("s3", region_name="auto", endpoint_url=target["endpoint_url"], config=target["client_config"])
    return source_client, source["bucket_name"], target_client, target["bucket_name"]


def _whole_seconds(dt):
    return dt.replace(microsecond=0)


def fingerprint(bucket, key, head):
    value = [bucket, key, head["ETag"], head["ContentLength"], _whole_seconds(head["LastModified"]).isoformat()]
    return sha256(json.dumps(value, ensure_ascii=True).encode()).hexdigest()


@dataclass
class Entry:
    key: str
    head: dict
    marker: str
    destination: dict | None
    state: str
    content_type: str


def inventory(source, source_bucket, destination, target_bucket, prefixes):
    entries = []
    seen = set()
    for prefix in prefixes:
        if not is_allowed_public_key(prefix):
            raise CommandError(f"Prefijo fuera del alcance público permitido: {prefix!r}.")
        for page in source.get_paginator("list_objects_v2").paginate(Bucket=source_bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                key = item["Key"]
                if key.endswith("/") or key in seen:
                    continue
                if not is_allowed_public_key(key):
                    raise CommandError(f"Clave fuera del alcance público permitido: {key!r}.")
                seen.add(key)
                head = source.head_object(Bucket=source_bucket, Key=key)
                if (head["ETag"], head["ContentLength"], _whole_seconds(head["LastModified"])) != (
                    item["ETag"], item["Size"], _whole_seconds(item["LastModified"]),
                ):
                    raise CommandError("El origen cambió durante el inventario. Detén las cargas y repite.")
                metadata = head.get("Metadata", {})
                if {SOURCE_MARKER, HASH_MARKER} & metadata.keys():
                    raise CommandError("El origen contiene metadatos reservados de la publicación.")
                marker = fingerprint(source_bucket, key, head)
                content_type = resolve_content_type(key, head)
                try:
                    target = destination.head_object(Bucket=target_bucket, Key=key)
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") not in {"404", "NoSuchKey", "NotFound"}:
                        raise
                    target = None
                state = "copiar"
                if target is not None:
                    target_metadata = target.get("Metadata", {})
                    expected_metadata = {
                        **metadata,
                        SOURCE_MARKER: marker,
                        HASH_MARKER: target_metadata.get(HASH_MARKER, ""),
                    }
                    reusable = (
                        target["ContentLength"] == head["ContentLength"]
                        and target_metadata == expected_metadata
                        and re.fullmatch(r"[0-9a-f]{64}", target_metadata.get(HASH_MARKER, ""))
                        and target.get("ContentType") == content_type
                        and target.get("CacheControl") == PUBLIC_MEDIA_CACHE_CONTROL
                    )
                    state = "reutilizar" if reusable else "conflicto"
                entries.append(Entry(key, head, marker, target, state, content_type))
    return entries


def verify(destination, bucket, entry, expected_hash):
    head = destination.head_object(Bucket=bucket, Key=entry.key)
    if head.get("CacheControl") != PUBLIC_MEDIA_CACHE_CONTROL:
        raise CommandError(f"Cache-Control inesperado en {json.dumps(entry.key, ensure_ascii=False)}.")
    digest = sha256()
    size = 0
    response = destination.get_object(Bucket=bucket, Key=entry.key, IfMatch=head["ETag"])
    with closing(response["Body"]) as body:
        while chunk := body.read(READ_SIZE):
            digest.update(chunk)
            size += len(chunk)
    if size != entry.head["ContentLength"] or digest.hexdigest() != expected_hash:
        raise CommandError(f"Falló la verificación SHA-256 de {json.dumps(entry.key, ensure_ascii=False)}.")


def upload(destination, bucket, entry, file, headers):
    if entry.head["ContentLength"] <= PART_SIZE:
        destination.put_object(Bucket=bucket, Key=entry.key, Body=file, IfNoneMatch="*", **headers)
        return
    part_size = max(PART_SIZE, (entry.head["ContentLength"] + 9998) // 9999)
    upload_id = destination.create_multipart_upload(Bucket=bucket, Key=entry.key, **headers)["UploadId"]
    try:
        parts = []
        while chunk := file.read(part_size):
            number = len(parts) + 1
            response = destination.upload_part(
                Bucket=bucket, Key=entry.key, UploadId=upload_id, PartNumber=number, Body=chunk,
            )
            parts.append({"PartNumber": number, "ETag": response["ETag"]})
        destination.complete_multipart_upload(
            Bucket=bucket, Key=entry.key, UploadId=upload_id, MultipartUpload={"Parts": parts}, IfNoneMatch="*",
        )
    except BaseException:
        try:
            destination.abort_multipart_upload(Bucket=bucket, Key=entry.key, UploadId=upload_id)
        except (BotoCoreError, ClientError, OSError):
            pass
        raise


def copy_entry(source, source_bucket, destination, target_bucket, entry):
    current = source.head_object(Bucket=source_bucket, Key=entry.key)
    if fingerprint(source_bucket, entry.key, current) != entry.marker:
        raise CommandError("El origen cambió después del inventario. Detén las cargas y repite.")
    response = source.get_object(Bucket=source_bucket, Key=entry.key, IfMatch=entry.head["ETag"])
    with closing(response["Body"]) as body, TemporaryFile() as file:
        digest = sha256()
        size = 0
        while chunk := body.read(READ_SIZE):
            file.write(chunk)
            digest.update(chunk)
            size += len(chunk)
        if size != entry.head["ContentLength"]:
            raise CommandError("La descarga de origen está incompleta; no se publicó el objeto.")
        current = source.head_object(Bucket=source_bucket, Key=entry.key)
        if fingerprint(source_bucket, entry.key, current) != entry.marker:
            raise CommandError("El origen cambió durante la descarga; no se publicó el objeto.")
        headers = {
            "ContentType": entry.content_type,
            "CacheControl": PUBLIC_MEDIA_CACHE_CONTROL,
            "Metadata": {
                **entry.head.get("Metadata", {}),
                SOURCE_MARKER: entry.marker,
                HASH_MARKER: digest.hexdigest(),
            },
        }
        file.seek(0)
        upload(destination, target_bucket, entry, file, headers)
    verify(destination, target_bucket, entry, digest.hexdigest())


class Command(BaseCommand):
    help = "Publica miniaturas y vistas previas cortas del bucket privado al bucket público CDN en R2. Simula por defecto."
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Solo inventario y metadatos; no descarga ni escribe.")
        mode.add_argument("--aplicar", action="store_true", help="Copia los archivos ausentes con caché inmutable y SHA-256.")
        mode.add_argument("--verificar", action="store_true", help="Verifica Cache-Control y SHA-256 en el bucket público.")
        scope = parser.add_mutually_exclusive_group()
        scope.add_argument("--solo-miniaturas", action="store_true", help="Procesa únicamente upload/Miniaturas/.")
        scope.add_argument("--solo-previews", action="store_true", help="Procesa únicamente upload/previews/.")

    def handle(self, *args, **options):
        if options["solo_miniaturas"]:
            prefixes = ("upload/Miniaturas/",)
        elif options["solo_previews"]:
            prefixes = ("upload/previews/",)
        else:
            prefixes = ALLOWED_PREFIXES

        copied = 0
        verified = 0
        try:
            source, source_bucket, destination, target_bucket = create_clients()
            self.stdout.write(
                f"Origen privado: {source_bucket}; destino público CDN: {target_bucket}; prefijos: {', '.join(prefixes)}."
            )
            entries = inventory(source, source_bucket, destination, target_bucket, prefixes)
            total = sum(entry.head["ContentLength"] for entry in entries)
            pending = sum(entry.state == "copiar" for entry in entries)
            conflicts = sum(entry.state == "conflicto" for entry in entries)
            self.stdout.write(f"Inventario: {len(entries)} objetos; {total} bytes ({total / 1024**3:.3f} GiB).")
            for entry in entries:
                self.stdout.write(
                    f"{entry.state}: {json.dumps(entry.key, ensure_ascii=False)} "
                    f"({entry.head['ContentLength']} bytes, {entry.content_type})"
                )
            self.stdout.write(
                f"Por copiar: {pending}; reutilizables: {len(entries) - pending - conflicts}; "
                f"conflictos: {conflicts}; bajas: 0."
            )
            if conflicts:
                raise CommandError("Hay conflictos en el bucket público; no se sobrescribe ningún archivo.")
            if not entries and (options["aplicar"] or options["verificar"]):
                raise CommandError("El inventario está vacío; comprueba el bucket privado y los prefijos.")
            if options["verificar"] and pending:
                raise CommandError("Hay archivos pendientes de copiar; la verificación está incompleta.")
            if not options["aplicar"] and not options["verificar"]:
                self.stdout.write("Simulación de solo lectura: no se descargaron ni escribieron medios.")
                return
            for entry in entries:
                if entry.state == "copiar":
                    copy_entry(source, source_bucket, destination, target_bucket, entry)
                    copied += 1
                else:
                    verify(destination, target_bucket, entry, entry.destination["Metadata"][HASH_MARKER])
                    verified += 1
            after = inventory(source, source_bucket, destination, target_bucket, prefixes)
            if [(e.key, e.marker) for e in after] != [(e.key, e.marker) for e in entries]:
                raise CommandError("El origen cambió durante la publicación. Repite la simulación.")
            if any(e.state != "reutilizar" for e in after):
                raise CommandError("La comprobación posterior encontró archivos pendientes o en conflicto.")
        except (ImproperlyConfigured, BotoCoreError, ClientError, OSError) as error:
            raise CommandError(f"No se pudo completar la publicación en el CDN público: {error}") from error
        self.stdout.write(f"Publicación completada. Copiados: {copied}; verificados: {verified + copied}; bajas: 0.")
