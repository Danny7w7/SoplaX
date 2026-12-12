"""Repara en S3/R2 un MP4 con huecos sin descargarlo ni volver a subirlo entero.

La reparación (ver `video_jumps`) solo cambia unos bytes del índice `moov`, que va al principio
del archivo. La copia corregida se arma dentro del mismo almacenamiento: la primera parte se sube
ya corregida y el resto se copia del original del lado del servidor. Se comprueba entera antes de
reemplazar al original, y el reemplazo deja el `mdat` byte a byte en su sitio: quien esté viendo
el video no nota el cambio. Los saltos quedan anotados en los metadatos del propio objeto.
"""
import math
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from storages.backends.s3 import S3Storage
from storages.utils import clean_name

from .video_jumps import Cut, VideoJumpError
from .video_timeline import VideoTimelineError, read_moov


MIB = 1024 * 1024
# R2 exige que todas las partes de una carga multiparte, menos la última, midan lo mismo.
PART_BYTES = 8 * MIB
# CopyObject admite como máximo 5 GiB.
MAX_COPY_BYTES = 5 * 1024 * MIB
JUMPS_METADATA_KEY = "saltos"
MAX_METADATA_CHARS = 1800


def encode_jumps(jumps):
    text = ",".join(f"{cut.start:.2f}:{cut.seconds:.2f}" for cut in jumps)
    return text if len(text) <= MAX_METADATA_CHARS else None


def decode_jumps(text):
    cuts = []
    for item in (text or "").split(","):
        start, _, seconds = item.partition(":")
        try:
            cuts.append(Cut(float(start), float(seconds)))
        except ValueError:
            continue
    return tuple(cuts)


class _S3Reader:
    def __init__(self, client, bucket, key):
        self.client = client
        self.bucket = bucket
        self.key = key
        self.size = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, offset, length):
        if length <= 0 or (self.size is not None and offset >= self.size):
            return b""
        try:
            response = self.client.get_object(
                Bucket=self.bucket, Key=self.key, Range=f"bytes={offset}-{offset + length - 1}",
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "InvalidRange":
                return b""
            raise VideoTimelineError("No se pudo leer el índice del MP4 guardado.") from None
        except BotoCoreError:
            raise VideoTimelineError("No se pudo leer el índice del MP4 guardado.") from None
        total = str(response.get("ContentRange", "")).rpartition("/")[2]
        if total.isdigit():
            self.size = int(total)
        body = response["Body"]
        try:
            return body.read()
        finally:
            body.close()


class StoredMP4:
    """Un MP4 guardado en S3/R2."""

    def __init__(self, storage, name):
        if not isinstance(storage, S3Storage):
            raise VideoJumpError("La reparación solo funciona con el almacenamiento S3 o R2.")
        self.name = name
        self.client = storage.connection.meta.client
        self.bucket = storage.bucket_name
        self.key = storage._normalize_name(clean_name(name))

    def read_moov(self):
        return read_moov(_S3Reader(self.client, self.bucket, self.key))

    def head(self, key=None):
        try:
            return self.client.head_object(Bucket=self.bucket, Key=key or self.key)
        except (BotoCoreError, ClientError):
            raise VideoJumpError("No se pudo consultar el MP4 guardado.") from None

    def recorded_jumps(self):
        """Saltos anotados en los metadatos del objeto por una reparación anterior."""
        return decode_jumps(self.head().get("Metadata", {}).get(JUMPS_METADATA_KEY))

    def repair(self, moov_offset, moov, plan, jumps):
        """Reemplaza el MP4 por una copia con el índice corregido y `jumps` en sus metadatos."""
        expected = plan.apply(moov)
        if len(expected) != len(moov):
            raise VideoJumpError("La reparación cambiaría el tamaño del índice del MP4.")
        head = self.head()
        size = head["ContentLength"]
        if size > MAX_COPY_BYTES:
            raise VideoJumpError("El MP4 supera 5 GiB; no se puede reparar con una copia.")
        metadata = dict(head.get("Metadata", {}))
        encoded = encode_jumps(jumps)
        if encoded:
            metadata[JUMPS_METADATA_KEY] = encoded
        else:
            metadata.pop(JUMPS_METADATA_KEY, None)
        parameters = {
            name: head[name]
            for name in ("ContentType", "CacheControl", "ContentDisposition", "ContentEncoding", "ContentLanguage")
            if head.get(name)
        }
        temporary = f"{self.key}.reparando-{uuid4().hex[:12]}"
        replaced = False
        try:
            self._write_copy(temporary, size, head["ETag"], moov_offset, expected, metadata, parameters)
            self._verify(temporary, size, moov_offset, expected)
            self.client.copy_object(
                Bucket=self.bucket, Key=self.key, CopySource={"Bucket": self.bucket, "Key": temporary},
                CopySourceIfMatch=self.head(temporary)["ETag"], MetadataDirective="COPY",
            )
            replaced = True
            self._verify(self.key, size, moov_offset, expected)
        except (BotoCoreError, ClientError):
            if replaced:
                raise VideoJumpError("El MP4 se reemplazó, pero no se pudo comprobar; revisa el video.") from None
            raise VideoJumpError("No se pudo escribir la copia reparada del MP4; el original no cambió.") from None
        finally:
            try:
                self.client.delete_object(Bucket=self.bucket, Key=temporary)
            except (BotoCoreError, ClientError):
                pass

    def _write_copy(self, key, size, etag, moov_offset, moov, metadata, parameters):
        part = max(PART_BYTES, math.ceil((moov_offset + len(moov)) / MIB) * MIB)
        first_end = min(part, size)
        response = self.client.get_object(
            Bucket=self.bucket, Key=self.key, Range=f"bytes=0-{first_end - 1}", IfMatch=etag,
        )
        body = response["Body"]
        try:
            first = bytearray(body.read())
        finally:
            body.close()
        if len(first) != first_end:
            raise VideoJumpError("No se pudo leer el inicio del MP4 guardado.")
        first[moov_offset:moov_offset + len(moov)] = moov

        if size <= part:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=bytes(first), Metadata=metadata, **parameters)
            return
        upload = self.client.create_multipart_upload(Bucket=self.bucket, Key=key, Metadata=metadata, **parameters)
        upload_id = upload["UploadId"]
        try:
            parts = [{
                "PartNumber": 1,
                "ETag": self.client.upload_part(
                    Bucket=self.bucket, Key=key, UploadId=upload_id, PartNumber=1, Body=bytes(first),
                )["ETag"],
            }]
            start = part
            while start < size:
                end = min(start + part, size) - 1
                number = len(parts) + 1
                copied = self.client.upload_part_copy(
                    Bucket=self.bucket, Key=key, UploadId=upload_id, PartNumber=number,
                    CopySource={"Bucket": self.bucket, "Key": self.key},
                    CopySourceRange=f"bytes={start}-{end}", CopySourceIfMatch=etag,
                )
                parts.append({"PartNumber": number, "ETag": copied["CopyPartResult"]["ETag"]})
                start = end + 1
            self.client.complete_multipart_upload(
                Bucket=self.bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": parts},
            )
        except Exception:
            try:
                self.client.abort_multipart_upload(Bucket=self.bucket, Key=key, UploadId=upload_id)
            except (BotoCoreError, ClientError):
                pass
            raise

    def _verify(self, key, size, moov_offset, moov):
        if self.head(key)["ContentLength"] != size:
            raise VideoJumpError("La copia reparada del MP4 no tiene el tamaño del original.")
        reader = _S3Reader(self.client, self.bucket, key)
        if reader.read(moov_offset, len(moov)) != moov:
            raise VideoJumpError("El índice de la copia reparada no coincide con el esperado.")
