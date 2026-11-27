"""Version checks, concurrency and evidence boundaries for the video route."""

import unittest
from unittest.mock import MagicMock, Mock, patch

from fastapi import HTTPException

from apps.evidence_desk import people


class VideoTests(unittest.TestCase):
    def setUp(self):
        self.key = "desk/" + "a" * 32 + "/clip.mp4"
        self.lib = Mock()
        self.lib.metadata.return_value = {"version": "v1", "size": 5}
        self.config = patch.dict("os.environ", {"FOLIO_FACE_HOME": "/nonexistent"})
        self.config.start()
        self.addCleanup(self.config.stop)

    def test_version_mismatch_skips_download(self):
        with self.assertRaises(HTTPException) as exc:
            people.recognize(self.lib, self.key, "v0")
        self.assertEqual(exc.exception.status_code, 409)
        self.lib.original.assert_not_called()

    def test_size_and_concurrency_guards_skip_download(self):
        with people.busy, self.assertRaises(HTTPException) as exc:
            people.recognize(self.lib, self.key, "v1")
        self.assertEqual(exc.exception.status_code, 409)
        self.lib.metadata.return_value["size"] = people.MAX_BYTES + 1
        with self.assertRaises(HTTPException) as exc:
            people.recognize(self.lib, self.key, "v1")
        self.assertEqual(exc.exception.status_code, 415)
        self.lib.original.assert_not_called()

    def test_foreign_key_blocked_before_metadata(self):
        with self.assertRaises(HTTPException):
            people.recognize(self.lib, "other/clip.mp4", "v1")
        self.lib.metadata.assert_not_called()

    def test_truncated_download_releases_lock(self):
        self.lib.original.return_value = MagicMock()
        self.lib.original.return_value.__enter__.return_value.iter_content.return_value = [
            b"abc"
        ]
        with patch.dict(
            "sys.modules", {"cv2": Mock(error=OSError), "av": Mock(FFmpegError=OSError)}
        ), self.assertRaises(HTTPException) as exc:
            people.recognize(self.lib, self.key, "v1")
        self.assertEqual(exc.exception.status_code, 502)
        self.assertFalse(people.busy.locked())

    def test_no_overlap_for_separate_faces(self):
        self.assertEqual(people.overlap((0, 0, 10, 10), (10, 0, 20, 10)), 0)
        self.assertEqual(people.overlap((0, 0, 10, 10), (0, 0, 10, 10)), 1)
