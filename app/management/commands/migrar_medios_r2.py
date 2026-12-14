"""Copy current upload/ objects from AWS to R2, without accessing the database."""
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from tempfile import TemporaryFile

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError

from project.media_storage import r2_storage_options, s3_storage_options


PART_SIZE = 16 * 1024 * 1024
READ_SIZE = 1024 * 1024
SOURCE_MARKER = "soplax-r2-source"
HASH_MARKER = "soplax-r2-sha256"
HEADERS = ("ContentType", "CacheControl", "ContentDisposition", "ContentEncoding", "ContentLanguage", "Expires")


def create_clients():
    source = s3_storage_options()
    target = r2_storage_options()
    # The AWS identity is only used against the explicit AWS endpoint.
    source_client = boto3.Session().client(
        "s3", region_name=source["region_name"], endpoint_url=source["endpoint_url"],
        config=Config(signature_version="s3v4", s3={"addressing_style": source["addressing_style"]}),
    )
    target_client = boto3.Session(
        aws_access_key_id=target["access_key"], aws_secret_access_key=target["secret_key"], aws_session_token=None,
    ).client("s3", region_name="auto", endpoint_url=target["endpoint_url"], config=target["client_config"])
    return source_client, source["bucket_name"], target_client, target["bucket_name"]


def fingerprint(bucket, key, head):
    value = [bucket, key, head["ETag"], head["ContentLength"], head["LastModified"].isoformat()]
    return sha256(json.dumps(value, ensure_ascii=True).encode()).hexdigest()


@dataclass
class Entry:
    key: str
    head: dict
    marker: str
    destination: dict | None
    state: str


def inventory(source, source_bucket, destination, target_bucket, prefix):
    entries = []
    for page in source.get_paginator("list_objects_v2").paginate(Bucket=source_bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            key = item["Key"]
            head = source.head_object(Bucket=source_bucket, Key=key)
            if (head["ETag"], head["ContentLength"], head["LastModified"]) != (
                item["ETag"], item["Size"], item["LastModified"],
            ):
                raise CommandError("El origen cambió durante el inventario. Detén las cargas y repite.")
            metadata = head.get("Metadata", {})
            if {SOURCE_MARKER, HASH_MARKER} & metadata.keys():
                raise CommandError("El origen contiene metadatos reservados de la migración.")
            marker = fingerprint(source_bucket, key, head)
            try:
                target = destination.head_object(Bucket=target_bucket, Key=key)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") not in {"404", "NoSuchKey", "NotFound"}:
                    raise
                target = None
            state = "copiar"
            if target is not None:
                target_metadata = target.get("Metadata", {})
                expected_metadata = {**metadata, SOURCE_MARKER: marker,
                                     HASH_MARKER: target_metadata.get(HASH_MARKER, "")}
                reusable = (
                    target["ContentLength"] == head["ContentLength"]
                    and target_metadata == expected_metadata
                    and re.fullmatch(r"[0-9a-f]{64}", target_metadata.get(HASH_MARKER, ""))
                    and all(target.get(name) == head.get(name) for name in HEADERS)
                )
                state = "reutilizar" if reusable else "conflicto"
            entries.append(Entry(key, head, marker, target, state))
    return entries


def verify(destination, bucket, entry, expected_hash):
    head = destination.head_object(Bucket=bucket, Key=entry.key)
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
    # Bounded memory, up to 10,000 parts, atomic create-only completion.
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
            # Do not mask the original failure or delete committed objects.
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
        headers = {name: entry.head[name] for name in HEADERS if name in entry.head}
        headers["Metadata"] = {
            **entry.head.get("Metadata", {}), SOURCE_MARKER: entry.marker, HASH_MARKER: digest.hexdigest(),
        }
        file.seek(0)
        upload(destination, target_bucket, entry, file, headers)
    verify(destination, target_bucket, entry, digest.hexdigest())


class Command(BaseCommand):
    help = "Copia medios de AWS S3 a R2 conservando las claves. Simula por defecto y nunca consulta la base."
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Solo inventario y metadatos; no descarga medios.")
        mode.add_argument("--aplicar", action="store_true", help="Copia los archivos ausentes y verifica SHA-256.")
        mode.add_argument("--verificar", action="store_true", help="Lee R2 y verifica SHA-256; no escribe.")
        parser.add_argument("--prefijo", default="upload/", help="Prefijo dentro de upload/; por defecto upload/.")

    def handle(self, *args, **options):
        prefix = options["prefijo"]
        if not prefix.startswith("upload/") or ".." in prefix.split("/") or "\\" in prefix:
            raise CommandError("El prefijo debe estar dentro de upload/ y no contener segmentos '..'.")
        copied = 0
        verified = 0
        try:
            source, source_bucket, destination, target_bucket = create_clients()
            self.stdout.write(f"Origen AWS: {source_bucket}; destino R2: {target_bucket}; prefijo: {prefix}.")
            entries = inventory(source, source_bucket, destination, target_bucket, prefix)
            total = sum(entry.head["ContentLength"] for entry in entries)
            pending = sum(entry.state == "copiar" for entry in entries)
            conflicts = sum(entry.state == "conflicto" for entry in entries)
            self.stdout.write(f"Inventario: {len(entries)} objetos; {total} bytes ({total / 1024**3:.3f} GiB).")
            for entry in entries:
                self.stdout.write(f"{entry.state}: {json.dumps(entry.key, ensure_ascii=False)} ({entry.head['ContentLength']} bytes)")
            self.stdout.write(
                f"Por copiar: {pending}; reutilizables: {len(entries) - pending - conflicts}; "
                f"conflictos: {conflicts}; modificaciones: 0; bajas: 0."
            )
            if conflicts:
                raise CommandError("Hay conflictos en R2; no se sobrescribe ningún archivo. Revisa el plan.")
            if not entries and (options["aplicar"] or options["verificar"]):
                raise CommandError("El inventario está vacío; comprueba el bucket y el prefijo de origen.")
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
                self.stdout.write(f"Verificado: {json.dumps(entry.key, ensure_ascii=False)}.")
            final = inventory(source, source_bucket, destination, target_bucket, prefix)
            if {entry.key: entry.marker for entry in final} != {entry.key: entry.marker for entry in entries}:
                raise CommandError("El origen cambió durante el proceso. Mantén detenidas las escrituras y revisa el plan.")
            if any(entry.state != "reutilizar" for entry in final):
                raise CommandError("El destino cambió durante el proceso. Revisa los conflictos antes de continuar.")
            self.stdout.write(f"Copiados: {copied}; Verificados: {verified}; modificaciones: 0; bajas: 0.")
        except CommandError as error:
            raise CommandError(f"{error} Copias verificadas antes del error: {copied}.") from None
        except (ImproperlyConfigured, BotoCoreError, ClientError, OSError) as error:
            # SDK errors may contain credentials or signed URLs; never print them.
            code = ""
            if isinstance(error, ClientError):
                code = f" Código S3: {error.response.get('Error', {}).get('Code', 'desconocido')}."
            message = str(error) if isinstance(error, ImproperlyConfigured) else (
                "Comprueba credenciales, permisos, conectividad y espacio temporal en la VPS."
            )
            raise CommandError(
                f"{message}{code} Copias verificadas antes del error: {copied}. "
                "Las copias terminadas se conservan; repite la simulación antes de continuar."
            ) from None
