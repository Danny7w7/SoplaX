import hashlib
import shutil
import subprocess
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from botocore.exceptions import ClientError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from ..models import Videos
from ..video_jumps import Cut, JumpPlan, JumpPolicy, VideoJumpError, jumps_from_list, plan_jumps
from ..video_repair import StoredMP4, decode_jumps, encode_jumps
from ..video_timeline import read_local_moov, read_local_timeline
from .test_video_previews import PreviewStorageTestCase, make_mp4


FFMPEG = skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Requiere FFmpeg y ffprobe")


def apply_plan(path, offset, plan):
    with open(path, "r+b") as file:
        for position, data in plan.patches:
            file.seek(offset + position)
            file.write(data)


def stream_duration(path, selector):
    result = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", selector, "-show_entries", "stream=duration",
        "-of", "csv=p=0", str(path),
    ], check=True, capture_output=True, text=True)
    return float(result.stdout.strip())


def make_parts(path, segments, *, audio):
    """MP4 sin audio, o con la imagen cortada y el audio continuo."""
    with TemporaryDirectory() as temporary:
        parts = []
        for index, (offset, seconds) in enumerate(segments):
            part = Path(temporary) / f"v{index}.ts"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24", "-t", str(seconds),
                "-c:v", "libx264", "-g", "24", "-an", "-output_ts_offset", str(offset), "-f", "mpegts", str(part),
            ], check=True, capture_output=True)
            parts.append(part.read_bytes())
        video = Path(temporary) / "video.ts"
        video.write_bytes(b"".join(parts))
        inputs = ["-copyts", "-start_at_zero", "-i", str(video)]
        maps = ["-map", "0:v"]
        if audio:
            sound = Path(temporary) / "audio.ts"
            end = segments[-1][0] + segments[-1][1]
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=r=48000", "-t", str(end), "-c:a", "aac",
                "-f", "mpegts", str(sound),
            ], check=True, capture_output=True)
            inputs += ["-i", str(sound)]
            maps += ["-map", "1:a"]
        subprocess.run([
            "ffmpeg", "-v", "error", *inputs, *maps, "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(path),
        ], check=True, capture_output=True)


@FFMPEG
class RealJumpTests(SimpleTestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))

    def test_a_lost_segment_becomes_a_jump_and_keeps_audio_in_sync(self):
        damaged = self.directory / "damaged.mp4"
        make_mp4(damaged, (0, 20, 1), (32, 18, 1))
        offset, moov = read_local_moov(damaged)

        plan = plan_jumps(moov)

        self.assertEqual(len(plan.jumps), 1)
        self.assertAlmostEqual(plan.jumps[0].start, 20, delta=0.2)
        # Se quita lo que falta en las dos pistas (el relleno del AAC acorta un poco el hueco del audio).
        self.assertAlmostEqual(plan.jumps[0].seconds, 12, delta=0.2)
        self.assertEqual((plan.freezes, plan.silences), ((), ()))
        self.assertTrue(plan.has_audio)
        size = damaged.stat().st_size

        apply_plan(damaged, offset, plan)

        self.assertEqual(damaged.stat().st_size, size)
        timeline = read_local_timeline(damaged)
        self.assertEqual(timeline.gaps, ())
        self.assertAlmostEqual(timeline.video.duration, 38, delta=0.2)
        self.assertAlmostEqual(stream_duration(damaged, "v:0"), stream_duration(damaged, "a:0"), delta=0.1)
        decoded = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(damaged), "-f", "null", "-"], capture_output=True, text=True,
        )
        self.assertEqual((decoded.returncode, decoded.stderr.strip()), (0, ""))
        self.assertEqual(plan_jumps(read_local_moov(damaged)[1]).jumps, ())

    def test_a_gap_only_in_the_image_stays_as_a_freeze(self):
        damaged = self.directory / "video-only-gap.mp4"
        make_parts(damaged, ((0, 10), (16, 10)), audio=True)

        plan = plan_jumps(read_local_moov(damaged)[1])

        self.assertEqual((plan.jumps, plan.patches), ((), ()))
        self.assertEqual(len(plan.freezes), 1)
        self.assertAlmostEqual(plan.freezes[0].seconds, 6, delta=0.1)

    def test_a_video_without_audio_is_repaired_too(self):
        damaged = self.directory / "silent.mp4"
        make_parts(damaged, ((0, 10), (16, 10)), audio=False)
        offset, moov = read_local_moov(damaged)

        plan = plan_jumps(moov)
        apply_plan(damaged, offset, plan)

        self.assertFalse(plan.has_audio)
        self.assertEqual(len(plan.jumps), 1)
        self.assertEqual(read_local_timeline(damaged).gaps, ())


class JumpPolicyTests(SimpleTestCase):
    policy = JumpPolicy(max_cuts=3, max_lost_percent=5, max_frozen_seconds=20)

    def test_a_few_short_jumps_are_enjoyable(self):
        self.assertEqual(self.policy.problems(duration=1000, jumps=(Cut(10, 10), Cut(500, 10))), [])

    def test_each_limit_is_reported(self):
        jumps = tuple(Cut(100 * index, 15) for index in range(4))
        freezes = (Cut(900, 25),)

        problems = self.policy.problems(duration=1000, jumps=jumps, freezes=freezes)

        self.assertEqual(problems, [
            "5 cortes (máximo 3)",
            "le falta el 5.7 % del contenido (60 s; máximo 5 %)",
            "25 s de imagen congelada (máximo 20 s)",
        ])

    @override_settings(VIDEO_CORTES_MAXIMOS=7, VIDEO_PERDIDA_MAXIMA_PORCENTAJE=3.5, VIDEO_CONGELADO_MAXIMO_SEGUNDOS=0)
    def test_limits_come_from_settings(self):
        self.assertEqual(JumpPolicy.from_settings(), JumpPolicy(7, 3.5, 0))

    def test_jumps_already_saved_move_with_the_new_ones(self):
        plan = JumpPlan(duration=100, jumps=(Cut(20, 10),), closed=(Cut(20, 10),))

        self.assertEqual(plan.merge_jumps((Cut(50, 5), Cut(10, 2))), (Cut(10, 2), Cut(20, 10), Cut(40, 5)))
        self.assertEqual(jumps_from_list([[1, 2], "roto", [3]]), (Cut(1.0, 2.0),))

    def test_jumps_round_trip_through_object_metadata(self):
        jumps = (Cut(1636.785, 10.005), Cut(2512.743, 10.005))

        self.assertEqual(decode_jumps(encode_jumps(jumps)), (Cut(1636.79, 10.01), Cut(2512.74, 10.01)))
        self.assertIsNone(encode_jumps(tuple(Cut(index, 1) for index in range(400))))


class FakeS3:
    """Lo justo de S3/R2 para la reparación, con la regla de R2 de partes del mismo tamaño."""

    def __init__(self, objects):
        self.objects = {
            key: {"Body": data, "Metadata": {}, "ContentType": "video/mp4", "ETag": self.etag(data)}
            for key, data in objects.items()
        }
        self.uploads = {}
        self.fail_copy = False

    @staticmethod
    def etag(data):
        return f'"{hashlib.md5(data).hexdigest()}"'

    @staticmethod
    def error(code):
        return ClientError({"Error": {"Code": code}}, "Operación")

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise self.error("404")
        item = self.objects[Key]
        return {"ContentLength": len(item["Body"]), "ETag": item["ETag"], "Metadata": dict(item["Metadata"]),
                "ContentType": item["ContentType"]}

    def get_object(self, Bucket, Key, Range=None, IfMatch=None):
        item = self.objects[Key]
        if IfMatch and IfMatch != item["ETag"]:
            raise self.error("PreconditionFailed")
        data = item["Body"]
        start, end = 0, len(data) - 1
        if Range:
            start, _, end = Range.removeprefix("bytes=").partition("-")
            start, end = int(start), min(int(end), len(data) - 1)
            if start >= len(data):
                raise self.error("InvalidRange")
        return {"Body": BytesIO(data[start:end + 1]), "ContentRange": f"bytes {start}-{end}/{len(data)}"}

    def put_object(self, Bucket, Key, Body, Metadata, ContentType=None):
        self.objects[Key] = {"Body": Body, "Metadata": Metadata, "ContentType": ContentType, "ETag": self.etag(Body)}

    def create_multipart_upload(self, Bucket, Key, Metadata, ContentType=None):
        upload_id = f"upload-{len(self.uploads)}"
        self.uploads[upload_id] = {"Key": Key, "Metadata": Metadata, "ContentType": ContentType, "parts": {}}
        return {"UploadId": upload_id}

    def upload_part(self, Bucket, Key, UploadId, PartNumber, Body):
        self.uploads[UploadId]["parts"][PartNumber] = Body
        return {"ETag": self.etag(Body)}

    def upload_part_copy(self, Bucket, Key, UploadId, PartNumber, CopySource, CopySourceRange, CopySourceIfMatch):
        source = self.objects[CopySource["Key"]]
        if CopySourceIfMatch != source["ETag"]:
            raise self.error("PreconditionFailed")
        start, _, end = CopySourceRange.removeprefix("bytes=").partition("-")
        data = source["Body"][int(start):int(end) + 1]
        self.uploads[UploadId]["parts"][PartNumber] = data
        return {"CopyPartResult": {"ETag": self.etag(data)}}

    def complete_multipart_upload(self, Bucket, Key, UploadId, MultipartUpload):
        upload = self.uploads.pop(UploadId)
        parts = [upload["parts"][part["PartNumber"]] for part in MultipartUpload["Parts"]]
        if len({len(part) for part in parts[:-1]}) > 1:
            raise self.error("InvalidPart")
        self.put_object(Bucket, Key, b"".join(parts), upload["Metadata"], upload["ContentType"])

    def abort_multipart_upload(self, Bucket, Key, UploadId):
        self.uploads.pop(UploadId, None)

    def copy_object(self, Bucket, Key, CopySource, CopySourceIfMatch, MetadataDirective):
        if self.fail_copy:
            raise self.error("InternalError")
        source = self.objects[CopySource["Key"]]
        if CopySourceIfMatch != source["ETag"]:
            raise self.error("PreconditionFailed")
        self.objects[Key] = dict(source)

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)


def stored_mp4(client, key):
    stored = StoredMP4.__new__(StoredMP4)
    stored.name = stored.key = key
    stored.client = client
    stored.bucket = "soplax"
    return stored


@FFMPEG
@patch("app.video_repair.MIB", 1)
@patch("app.video_repair.PART_BYTES", 4096)
class StoredRepairTests(SimpleTestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.path = directory / "damaged.mp4"
        make_mp4(self.path, (0, 20, 1), (32, 18, 1))
        self.original = self.path.read_bytes()
        self.offset, self.moov = read_local_moov(self.path)
        self.plan = plan_jumps(self.moov)
        apply_plan(self.path, self.offset, self.plan)
        self.expected = self.path.read_bytes()

    def test_the_original_is_replaced_only_by_a_checked_copy(self):
        client = FakeS3({"upload/videos/a.mp4": self.original})
        stored = stored_mp4(client, "upload/videos/a.mp4")

        offset, moov = stored.read_moov()
        stored.repair(offset, moov, self.plan, self.plan.jumps)

        self.assertEqual(list(client.objects), ["upload/videos/a.mp4"])
        repaired = client.objects["upload/videos/a.mp4"]
        self.assertEqual(repaired["Body"], self.expected)
        self.assertEqual(repaired["ContentType"], "video/mp4")
        self.assertEqual(decode_jumps(repaired["Metadata"]["saltos"]), stored.recorded_jumps())
        self.assertEqual(len(stored.recorded_jumps()), 1)
        self.assertEqual(client.uploads, {})

    def test_a_failed_replacement_keeps_the_original(self):
        client = FakeS3({"upload/videos/a.mp4": self.original})
        client.fail_copy = True
        stored = stored_mp4(client, "upload/videos/a.mp4")

        with self.assertRaisesMessage(VideoJumpError, "el original no cambió"):
            stored.repair(self.offset, self.moov, self.plan, self.plan.jumps)

        self.assertEqual(list(client.objects), ["upload/videos/a.mp4"])
        self.assertEqual(client.objects["upload/videos/a.mp4"]["Body"], self.original)


def fake_plan(jumps=(), freezes=(), has_audio=True, duration=1000.0):
    return JumpPlan(
        duration=duration, jumps=tuple(jumps), freezes=tuple(freezes), has_audio=has_audio,
        patches=((0, b"x"),) if jumps else (), closed=tuple(jumps),
    )


class FakeStored:
    instances = {}

    def __init__(self, storage, name):
        self.name = name
        self.repairs = []
        FakeStored.instances[name] = self

    def read_moov(self):
        return 32, self.name.encode()

    def recorded_jumps(self):
        return FakeStored.recorded_by_name.get(self.name, ())

    def repair(self, offset, moov, plan, jumps):
        if FakeStored.fail:
            raise VideoJumpError("No se pudo escribir la copia reparada del MP4; el original no cambió.")
        self.repairs.append((offset, moov, plan, jumps))


@override_settings(VIDEO_CORTES_MAXIMOS=10, VIDEO_PERDIDA_MAXIMA_PORCENTAJE=5, VIDEO_CONGELADO_MAXIMO_SEGUNDOS=20)
class RepararHuecosVideosTests(PreviewStorageTestCase):
    def setUp(self):
        super().setUp()
        FakeStored.instances = {}
        FakeStored.recorded_by_name = {}
        FakeStored.fail = False
        self.plans = {}
        self.enterContext(patch("app.management.commands.reparar_huecos_videos.StoredMP4", FakeStored))
        self.enterContext(patch(
            "app.management.commands.reparar_huecos_videos.plan_jumps",
            side_effect=lambda moov: self.plans.get(moov.decode(), fake_plan()),
        ))

    def video(self, name, plan=None, **fields):
        key = self.storage.save(f"upload/videos/{name}.mp4", BytesIO(b"mp4"))
        video = self.create_video(video=key, **fields)
        if plan is not None:
            self.plans[key] = plan
        return video

    def run_command(self, *args):
        stdout, stderr = StringIO(), StringIO()
        call_command("reparar_huecos_videos", *args, stdout=stdout, stderr=stderr)
        return stdout.getvalue()

    def test_dry_run_reports_without_writing(self):
        fine = self.video("fine", fake_plan([Cut(100, 10), Cut(500, 12)]))
        broken = self.video("broken", fake_plan([Cut(10 * index, 12) for index in range(1, 12)]))
        frozen = self.video("frozen", fake_plan(freezes=[Cut(10, 30)], has_audio=False))
        self.video("clean")

        output = self.run_command()

        self.assertIn(f"Video {fine.pk}: 2 huecos → saltos (22 s menos; 1000 s → 978 s).", output)
        self.assertIn(f"Video {broken.pk}: NO DISFRUTABLE: 11 cortes (máximo 10); le falta el 13.2 % del contenido", output)
        self.assertIn(f"Video {frozen.pk}: 1 tramos de imagen congelada que no se pueden saltar (30 s).", output)
        self.assertIn(f"Video {frozen.pk}: el MP4 no tiene pista de audio.", output)
        self.assertIn("Simulación: 2 videos por reparar (13 saltos, 154 s por quitar). Revisados: 4. Sin huecos: 1. "
                      "No disfrutables: 2. Sin audio: 1. Errores: 0.", output)
        self.assertIn(f"IDs no disfrutables (busca otra fuente): {broken.pk}, {frozen.pk}.", output)
        self.assertTrue(all(not stored.repairs for stored in FakeStored.instances.values()))
        fine.refresh_from_db()
        self.assertEqual((fine.saltos, fine.duracion_segundos), ([], 100))

    def test_apply_repairs_and_records_the_jumps(self):
        video = self.video("fine", fake_plan([Cut(100, 10)], duration=1000.4), saltos=[[300, 5]])

        output = self.run_command("--aplicar")

        stored = FakeStored.instances[video.video.name]
        self.assertEqual(len(stored.repairs), 1)
        self.assertEqual(stored.repairs[0][3], (Cut(100, 10), Cut(290, 5)))
        video.refresh_from_db()
        self.assertEqual(video.saltos, [[100, 10], [290, 5]])
        self.assertEqual(video.duracion_segundos, 990)
        self.assertIn(f"Video {video.pk}: reparado; 1 huecos → saltos", output)
        self.assertIn("Aplicado: 1 videos reparados (1 saltos, 10 s quitados).", output)

    def test_jumps_noted_in_the_file_are_restored_to_the_database(self):
        video = self.video("done", fake_plan(duration=990.0))
        FakeStored.recorded_by_name[video.video.name] = (Cut(100, 10),)

        self.assertIn("se recuperarán 1 saltos", self.run_command())
        video.refresh_from_db()
        self.assertEqual(video.saltos, [])

        self.assertIn("se recuperaron 1 saltos", self.run_command("--aplicar"))
        video.refresh_from_db()
        self.assertEqual((video.saltos, video.duracion_segundos), ([[100, 10]], 990))

    def test_a_failed_repair_keeps_the_record_and_fails_the_command(self):
        video = self.video("fine", fake_plan([Cut(100, 10)]))
        FakeStored.fail = True

        with self.assertRaisesMessage(CommandError, "Algunos videos fallaron"):
            self.run_command("--aplicar", "--video", str(video.pk))

        video.refresh_from_db()
        self.assertEqual((video.saltos, video.duracion_segundos), ([], 100))

    def test_skips_videos_without_file(self):
        self.create_video(video="")

        self.assertIn("Revisados: 0.", self.run_command())
        self.assertEqual(FakeStored.instances, {})
        self.assertTrue(Videos.objects.filter(video="").exists())
