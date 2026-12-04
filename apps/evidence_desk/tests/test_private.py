"""Ownership, durable retries, authenticated history and version-local evidence."""

from hashlib import sha256
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from uuid import uuid4
import unittest

from fastapi import HTTPException

from apps.evidence_desk.conversations import Conversations
from apps.evidence_desk.jobs import Workers
from apps.evidence_desk.library import UserLibrary
from apps.evidence_desk.library_qa import locator
from apps.evidence_desk.state import State
from apps.evidence_desk import media, metrics
from make_media import make_media


class PrivateLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = State(self.temp.name)
        self.a = self.state.add_user("a", "test-only-a-long", "bkt123456")
        self.b = self.state.add_user("b", "test-only-b-long", "bkt654321")
        self.chats = Conversations(self.state)

    def upload(self, owner, data=b"written content", request=None, **kwargs):
        with self.state.temporary() as temporary:
            temporary.write(data)
            path = Path(temporary.name)
        return self.state.save_upload(owner, request or uuid4().hex, "item.txt", "text/plain", len(data), sha256(data).hexdigest(), path, **kwargs)

    def test_same_operation_reuses_version_and_job(self):
        request = uuid4().hex
        first = self.upload(self.a, request=request)
        self.assertEqual(self.upload(self.a, request=request)["version"], first["version"])
        with self.assertRaises(HTTPException) as mismatch:
            self.upload(self.a, b"different", request=request)
        self.assertEqual(mismatch.exception.status_code, 409)
        with self.state.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        self.assertEqual(list(self.state.staging.iterdir()), [])

    def test_upgrades_keep_old_versions_until_policy_removal(self):
        first = self.upload(self.a)
        second = self.upload(self.a, b"new version", key=first["key"], expected=first["version"])
        self.assertEqual(first["key"], second["key"])
        reloaded = State(self.temp.name)
        self.assertEqual(reloaded.original_path(self.a, first["key"], first["version"]).read_bytes(), b"written content")
        self.assertEqual(reloaded.version(self.a, first["key"])["id"], second["version"])
        with self.assertRaises(HTTPException) as failure:
            reloaded.original_path(self.b, first["key"], first["version"])
        self.assertEqual(failure.exception.status_code, 404)
        reloaded.schedule_purge(self.a, first["key"], first["version"])
        with self.assertRaises(HTTPException) as purged:
            reloaded.version(self.a, first["key"], first["version"])
        self.assertEqual(purged.exception.status_code, 410)

    def test_chat_snapshot_survives_restart_and_stays_owned(self):
        item = self.upload(self.a)
        chat = self.chats.create(self.a)["id"]
        turn = uuid4().hex
        self.assertEqual(self.chats.begin(self.a, chat, turn, "目前有哪些文件？")["model_history"], [])
        data = dict(answer="item.txt [1]", evidence=[locator(item)], cited=[1], warnings=[])
        self.assertTrue(self.chats.finish(self.a, chat, turn, data=data))
        conversations = Conversations(State(self.temp.name))
        self.assertEqual(conversations.open(self.a, chat)["turns"][0]["data"], data)
        self.assertEqual(conversations.begin(self.a, chat, turn, "目前有哪些文件？")["data"], data)
        self.assertEqual(conversations.begin(self.a, chat, uuid4().hex, "它是什么？")["model_history"], [
            {"role": "user", "content": "目前有哪些文件？"}, {"role": "assistant", "content": data["answer"]}])
        with self.assertRaises(HTTPException):
            conversations.open(self.b, chat)
        with self.assertRaises(HTTPException):
            conversations.remove(self.b, chat)

    def test_import_only_admits_reconciled_legacy_sources(self):
        legacy_key = "desk/" + "a" * 32 + "/item.txt"
        self.upload(self.a, legacy=("bktold123", legacy_key, "v1"))
        batch = [dict(id="legacy-chat", turns=[dict(question="问什么？", data=dict(answer="内容 [1]", evidence=[
            dict(key=legacy_key, version="v1", text="内容", span=dict(unit="chars", start=0, end=2))
        ]))])]
        self.assertEqual(self.chats.import_chats(self.a, batch), dict(imported=1, skipped=0, held=0))
        self.assertEqual(self.chats.import_chats(self.a, batch)["skipped"], 1)
        self.assertEqual(self.chats.import_chats(self.b, batch)["held"], 1)
        chat = self.chats.list(self.b)[0]["id"]
        self.assertIsNone(self.chats.open(self.b, chat)["turns"][0]["data"])

    def test_sessions_are_revocable_and_files_exclude_removed(self):
        token = self.state.login("A", "test-only-a-long")
        self.assertEqual(self.state.authenticate(token)["id"], self.a)
        self.state.logout(token)
        with self.assertRaises(HTTPException):
            self.state.authenticate(token)
        item = self.upload(self.a)
        other = self.upload(self.b)
        self.state.remove(self.a, item["key"], item["version"])
        lib = UserLibrary(self.state, self.state.user("a"))
        self.assertEqual(lib.catalog(), [])
        self.assertEqual(self.state.versions(self.b)[0]["id"], other["version"])

    def test_cloud_sync_polls_saved_upload_without_a_second_put(self):
        item = self.upload(self.a)
        row = self.state.version(self.a, item["key"], item["version"])
        lib = Mock()
        lib.cloud.put_version.return_value = True
        worker = Workers(self.state)
        updates, delay, _ = worker.sync(lib, item, row, 0)
        self.assertGreater(delay, 0)
        self.assertEqual(updates["stage"], "uploaded")
        lib.cloud.metadata.return_value = dict(version="v1", size=item["size"], state="ready", stage=None, error=None)
        updates, delay, summary = worker.sync(lib, item, {**row, **updates}, 0)
        self.assertIsNone(delay)
        self.assertTrue(summary)
        self.assertEqual(updates["cloud_version"], "v1")
        lib.cloud.put_version.assert_called_once()

    def test_graphon_matches_must_resolve_to_same_local_version(self):
        item = self.upload(self.a)
        lib = UserLibrary(self.state, self.state.user("a"))
        local = dict(lib.metadata(item["key"]), state="ready", cloud_version="v1")
        lib.cloud = Mock()
        lib.cloud.locate.return_value = ([
            dict(key=local["cloud_key"], versionId="wrong", unit="file"),
            dict(key="desk/" + "b" * 32 + "/item.txt", versionId="v1", unit="file"),
        ], [])
        matched, _ = lib.locate("item", [local])
        self.assertEqual(matched, [])
        lib.cloud.read_spans.assert_not_called()

    def test_local_sample_budget_and_followup_frame_reuse(self):
        folder = Path(self.temp.name) / "fixture"
        make_media(folder)
        raw = (folder / "item-b.mp4").read_bytes()
        with self.state.temporary() as temporary:
            temporary.write(raw)
            staged = Path(temporary.name)
        item = self.state.save_upload(self.a, uuid4().hex, "item.mp4", "video/mp4", len(raw), sha256(raw).hexdigest(), staged)
        lib = UserLibrary(self.state, self.state.user("a"))
        trace = Counter()
        token = metrics.active.set(trace)
        try:
            first = media.visual_sources(lib, item, limit=6)
            self.assertTrue(0 < len(first) <= 6)
            self.assertGreaterEqual(trace["decoded_frames"], len(first))
            count = trace["decoded_frames"]
            hint = first[0][0]["span"]["start"]
            again = media.visual_sources(lib, item, limit=1, hints=(hint,))
            self.assertEqual(again, first[:1])
            self.assertEqual(trace["decoded_frames"], count)
            self.assertEqual(trace["cloud_download_calls"], 0)
        finally:
            metrics.active.reset(token)
