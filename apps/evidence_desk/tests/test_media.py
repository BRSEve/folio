"""Selected media, pinned versions and request-local context."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

from fastapi import HTTPException

from apps.evidence_desk import app, media, service


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.key, self.version = "a" * 32, "b" * 32
        self.lib = Mock(owner="user")
        self.item = dict(key=self.key, version=self.version, name="item.png", type="image/png", size=70, state="ready")
        self.lib.metadata.return_value = self.item
        self.chats = Mock()
        self.request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(chats=self.chats)))

    def test_changed_file_cannot_silently_retarget(self):
        self.chats.begin.return_value = dict(file=self.key, version="old", history=[], hints=[])
        with patch.object(app, "library", return_value=self.lib), self.assertRaises(HTTPException) as ctx:
            app.ask(app.Question(question="read", chat="c" * 32, id="d" * 32), self.request)
        self.assertEqual(ctx.exception.status_code, 409)
        self.lib.locate.assert_not_called()

    def test_empty_text_hit_keeps_version_locator(self):
        lib = object.__new__(service.Library)
        lib.api, lib.bucket, lib.token = "https://example.invalid", "test", ""
        key = "desk/" + self.key + "/clip.mp4"
        span = dict(key=key, versionId="v1", unit="seconds", start=4, end=6)
        hit = {"results": [{"key": key, "spans": [span, dict(span, versionId="old")]}]}
        read = {"results": [{"span": span, "text": "", "lines": []}]}
        matched = []
        with patch.object(service, "call", side_effect=[hit, read]) as api:
            sources, _ = lib.search("cup", key, "v1", matched)
        self.assertEqual(api.call_args_list[0].kwargs["json"]["keys"], [key])
        self.assertEqual(matched, [span])
        self.assertFalse(sources)

    def test_corrupt_picture_releases_visual_slot(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "corrupt"
            path.write_bytes(b"abc")
            self.lib.frame_dir.return_value = Path(directory)
            self.lib.raw_path.return_value = path
            with self.assertRaises(HTTPException) as ctx:
                media.visual_sources(self.lib, self.item, limit=1)
            self.assertEqual(ctx.exception.status_code, 422)
