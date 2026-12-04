"""Local album imports, deferred summaries and pinned answers."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from apps.evidence_desk.album_import import import_album, load_album
from apps.evidence_desk.service import evidence, frame_answer, video_answer
from apps.evidence_desk.state import State


class AlbumTests(unittest.TestCase):
    def test_uses_existing_version_and_never_schedules_summary(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "source"
            directory.mkdir()
            original = b"test original bytes"
            (directory / "clip.mp4").write_bytes(original)
            checksum = sha256(original).hexdigest()
            manifest = root / "files.json"
            shot = "2021-07-08T12:30:45+08:00"
            manifest.write_text(json.dumps([{
                "path": "clip.mp4", "name": "clip.mp4", "mime": "video/mp4",
                "size": len(original), "sha256": checksum, "capturedAt": shot,
            }]))
            state = State(root / "folio")
            owner = state.add_user("tester", "test-password-1", "bktPersonalTest")
            records = load_album(manifest)
            first = import_album(state, "tester", directory, records, root / "first.jsonl")
            second = import_album(state, "tester", directory, records, root / "second.jsonl")
            self.assertEqual(first["video"]["imported"], 1)
            self.assertEqual(second["video"]["duplicate"], 1)
            version, = state.versions(owner)
            self.assertEqual(state.public(version)["capturedAt"], shot)
            self.assertEqual(state.original_path(owner, version["file"], version["id"]).read_bytes(), original)
            self.assertEqual((directory / "clip.mp4").read_bytes(), original)
            with state.connect(write=True) as db:
                state.enqueue(db, owner, version["id"], "summary")
                self.assertEqual([r["kind"] for r in db.execute("SELECT kind FROM jobs")], ["index"])

    def test_mismatched_bytes_are_not_imported(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "file.jpg").write_bytes(b"actual")
            state = State(root / "folio")
            owner = state.add_user("tester", "test-password-1", "bktPersonalTest")
            records = [{"path": "file.jpg", "name": "file.jpg", "mime": "image/jpeg", "size": 6, "sha256": "0" * 64}]
            result = import_album(state, "tester", root, records, root / "report.jsonl")
            self.assertEqual(result["image"]["failed"], 1)
            self.assertEqual(state.versions(owner), [])

    def test_answer_keeps_adjacent_citations_and_exact_pinned_time(self):
        frame = evidence({"key": "video/sample.mp4", "versionId": "v1", "unit": "frame", "start": 3.98521}, "画面")
        result = video_answer(json.dumps({"items": [{
            "judgment": "scene", "observation": "里能看到岸边的礁石", "limitation": "画面看不出出行目的", "evidence": [1],
        }]}), [frame])
        self.assertIn("可以先看《sample.mp4》，能看到岸边的礁石 [1]", result)
        answer = frame_answer(json.dumps({"id": 1, "details": ["岸边的礁石", "属于户外旅游场景"]}), [frame])
        self.assertIn("《sample.mp4》3.99 秒附近，能看到岸边的礁石 [1]", answer)
        self.assertNotIn("旅游场景", answer)

    def test_scene_does_not_count_as_direct_match(self):
        frames = [evidence({"key": f"video/{name}.mp4", "versionId": "v1", "unit": "frame", "start": 2}, "画面")
                  for name in ("shore", "water")]
        rows = [
            {"judgment": "scene", "observation": "里能看到宽阔水面", "limitation": "看不清是不是海边", "evidence": [2]},
            {"judgment": "direct", "observation": "里能看到海浪和沙滩", "evidence": [1]},
        ]
        result = video_answer(json.dumps({"items": rows}), frames)
        self.assertTrue(result.startswith("我找到一段。可以先看《shore.mp4》"))
        self.assertIn("《water.mp4》里能看到宽阔水面，看不清是不是海边 [2]", result)
