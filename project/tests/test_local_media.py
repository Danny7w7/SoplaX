from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import RequestFactory, SimpleTestCase

from ..local_media import serve_local_media


class LocalMediaTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "clip.mp4").write_bytes(b"0123456789")
        (self.root / "poster.webp").write_bytes(b"poster")
        self.requests = RequestFactory()

    def get(self, filename, **headers):
        request = self.requests.get(f"/media/{filename}", headers=headers)
        response = serve_local_media(request, filename, self.root)
        self.addCleanup(response.close)
        return response

    def test_video_streams_the_requested_range(self):
        for requested, actual, body in (
            ("bytes=2-4", "2-4", b"234"),
            ("bytes=8-", "8-9", b"89"),
            ("bytes=-3", "7-9", b"789"),
            ("bytes=8-100", "8-9", b"89"),
        ):
            with self.subTest(requested=requested):
                response = self.get("clip.mp4", Range=requested)
                self.assertEqual(response.status_code, 206)
                self.assertEqual(response["Accept-Ranges"], "bytes")
                self.assertEqual(response["Content-Range"], f"bytes {actual}/10")
                self.assertEqual(response["Content-Length"], str(len(body)))
                self.assertEqual(b"".join(response.streaming_content), body)

    def test_video_range_starting_after_eof_is_unsatisfiable(self):
        response = self.get("clip.mp4", Range="bytes=10-")
        self.assertEqual(response.status_code, 416)
        self.assertEqual(response["Content-Range"], "bytes */10")
        self.assertEqual(b"".join(response.streaming_content), b"")

    def test_full_response_for_images_and_stale_video_validators(self):
        poster = self.get("poster.webp", Range="bytes=1-2")
        self.assertEqual(poster.status_code, 200)
        self.assertEqual(b"".join(poster.streaming_content), b"poster")
        video = self.get("clip.mp4", Range="bytes=2-4", **{"If-Range": '"old-version"'})
        self.assertEqual(video.status_code, 200)
        self.assertEqual(b"".join(video.streaming_content), b"0123456789")
