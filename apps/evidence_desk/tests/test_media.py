"""Selected media, pinned versions and request-local conversation context."""

import io
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from fastapi import HTTPException
from PIL import Image

from apps.evidence_desk import app, media, service


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.key = "desk/" + "a" * 32 + "/image.png"
        self.lib = Mock()
        self.lib.metadata.return_value = dict(key=self.key, version="v1")
        self.request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(library=self.lib))
        )

    def test_changed_file_cannot_silently_retarget(self):
        with self.assertRaises(HTTPException) as ctx:
            app.ask(
                app.Question(question="read", key=self.key, version="old"), self.request
            )
        self.assertEqual(ctx.exception.status_code, 409)
        self.lib.search.assert_not_called()

    def test_frame_pixels_sent_only_to_model(self):
        span = dict(key=self.key, versionId="v1", unit="image")
        row = service.evidence(span, "photo")
        self.lib.search.return_value = ([], [])
        history = [{"role": "user", "content": "read the sign"}]
        with patch.object(
            app, "visual_sources", return_value=[(row, "data:image/jpeg;base64,test")]
        ), patch.object(app, "answer", return_value=("green [1]", [1])) as answer:
            result = app.ask(
                app.Question(
                    question="what color?", key=self.key, version="v1", history=history
                ),
                self.request,
            )
        self.assertEqual(
            self.lib.search.call_args.args[:3],
            ("read the sign\nwhat color?", self.key, "v1"),
        )
        self.assertEqual(
            answer.call_args.args[2:], (history, [(1, "data:image/jpeg;base64,test")])
        )
        self.assertNotIn("base64", str(result))
        self.assertEqual(result["evidence"], [row])

    def test_empty_text_hit_keeps_video_locator(self):
        lib = object.__new__(service.Library)
        lib.api, lib.bucket, lib.token = "https://example.invalid", "test", ""
        span = dict(key=self.key, versionId="v1", unit="seconds", start=4, end=6)
        hits = {
            "results": [{"key": self.key, "spans": [span, dict(span, versionId="old")]}]
        }
        reads = {"results": [{"span": span, "text": "", "lines": []}]}
        matches = []
        with patch.object(service, "call", side_effect=[hits, reads]) as api:
            sources, _ = lib.search("cup", self.key, "v1", matches)
        self.assertEqual(api.call_args_list[0].kwargs["json"]["keys"], [self.key])
        self.assertEqual(matches, [span])
        self.assertFalse(sources)

    def test_corrupt_and_truncated_pictures(self):
        with io.BytesIO() as out:
            Image.new("RGB", (16, 16)).save(out, "PNG")
            valid = out.getvalue()
        for content, expected_size, code in [
            (valid, len(valid) + 1, 502),
            (b"abc", 3, 422),
        ]:
            response = MagicMock()
            self.lib.original.return_value = MagicMock()
            self.lib.original.return_value.__enter__.return_value = response
            response.iter_content.return_value = [content]
            with self.assertRaises(HTTPException) as ctx:
                media.visual_sources(
                    self.lib, dict(key=self.key, size=expected_size, version="v1"), []
                )
            self.assertEqual(ctx.exception.status_code, code)
