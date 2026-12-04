"""Shared-source browsing, search coverage and access boundaries."""

import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException

from apps.evidence_desk import app, service
from apps.evidence_desk.atm_bench import AtmBench, AtmCloud, TITLE, target_for
from apps.evidence_desk.conversations import Conversations
from apps.evidence_desk.state import State


BUCKET = "bktAtm12345"
RAW_KEY = "email/asset.txt"
RAW_SPAN = dict(key=RAW_KEY, versionId="ver_abc", unit="chars", start=0, end=6)


def cloud():
    result = object.__new__(AtmCloud)
    result.api = result.storage = "https://example.invalid"
    result.bucket, result.token = BUCKET, "test"
    return result


class AtmBenchTests(unittest.TestCase):
    def test_key_scopes_are_separate_and_benchmark_adapter_is_read_only(self):
        api = cloud()
        other = dict(RAW_SPAN, key="desk/" + "a" * 32 + "/asset.txt")
        hits = {"results": [dict(key=s["key"], spans=[s]) for s in [RAW_SPAN, other]]}
        with patch.object(service, "call", return_value=hits) as call:
            spans, _ = api.locate("topic", limit=3)
        self.assertEqual(spans, [RAW_SPAN])
        self.assertNotIn("keyPrefix", call.call_args.kwargs["json"])
        self.assertEqual(call.call_args.kwargs["json"]["target"], BUCKET)
        with self.assertRaises(HTTPException):
            api.sign(operation="PutObject", key=RAW_KEY)
        with self.assertRaises(HTTPException):
            api.original("image/../other.jpg", "v1")

    def test_paged_catalog_and_spans_are_bound_to_the_same_bucket(self):
        api = cloud()
        bench = AtmBench(BUCKET, None)
        bench.cloud = api
        raw = dict(key=RAW_KEY, kind="object", versionId="ver_abc", sizeBytes="6", contentType="text/plain", createdAt="2026-01-01", indexing={"state": "ready"})
        hits = {"results": [dict(key=RAW_KEY, spans=[RAW_SPAN])]}
        reads = {"results": [dict(span=RAW_SPAN, text="letter")]}
        with patch.object(service, "call", side_effect=[{"items": [raw], "nextCursor": "next"}, hits, reads]) as call:
            page = bench.files("document", "previous")
            sources, matches, _ = bench.search("subject", {"document"})
        self.assertEqual(page["nextCursor"], "next")
        self.assertEqual(page["files"][0]["collection"], TITLE)
        self.assertEqual(call.call_args_list[0].kwargs["params"]["cursor"], "previous")
        self.assertEqual(call.call_args_list[1].kwargs["json"]["keyPrefix"], "email/")
        self.assertEqual(call.call_args_list[2].kwargs["json"]["target"], BUCKET)
        self.assertEqual(matches, [[RAW_SPAN]])
        self.assertEqual(sources[0]["collectionTarget"], BUCKET)
        self.assertEqual(sources[0]["version"], "ver_abc")

    def test_shared_frame_cache_requires_the_same_owner_and_frame(self):
        first = AtmBench(BUCKET, None, "cache-owner-a")
        followup = AtmBench(BUCKET, None, "cache-owner-a")
        other = AtmBench(BUCKET, None, "cache-owner-b")
        for bench in (first, followup, other):
            self.addCleanup(bench.close)
        span = dict(key="video/cache.mp4", versionId="v1", unit="frame", start=1.5, quality="normal")
        frame = service.evidence(span, "采样帧"), "data:image/jpeg;base64,test"
        with patch("apps.evidence_desk.atm_bench.visual_sources", return_value=[frame]) as decode:
            references, _ = first.visual([[span]], 2)
            reused, _ = followup.visual(followup.previous_frames([references[0][0]]), 2, previous=True)
            self.assertEqual(references, reused)
            decode.assert_called_once()
            other.visual(other.previous_frames([references[0][0]]), 2, previous=True)
            self.assertEqual(decode.call_count, 2)

    def test_local_original_requires_an_intact_matching_cloud_version(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "movie.mp4"
            source.write_bytes(b"verified")
            manifest = root / "versions.json"
            manifest.write_text(json.dumps({
                "bucket": BUCKET, "root": tmp,
                "versions": {"video/movie.mp4": {"version": "v1", "size": 8, "sha256": sha256(b"verified").hexdigest()}},
            }))
            with patch.dict(os.environ, {"FOLIO_ATM_BENCH_LOCAL_VIDEO_MANIFEST": str(manifest)}):
                bench = AtmBench(BUCKET, tmp)
                try:
                    item = bench.metadata("video/movie.mp4", "v1")
                    self.assertIsNone(bench.local_original(dict(item, version="v2")))
                    self.assertIsNone(bench.local_original(item, limit=4))
                    snapshot = bench.local_original(item)
                    source.write_bytes(b"changed!")
                    self.assertEqual(snapshot.read_bytes(), b"verified")
                    changed = AtmBench(BUCKET, tmp)
                    try:
                        self.assertIsNone(changed.local_original(item))
                    finally:
                        changed.close()
                finally:
                    bench.close()

    def test_provider_guard_limits_shared_visual_egress_to_video_frames(self):
        picture = AtmBench(BUCKET, None).author(service.evidence(dict(key="image/p.jpg", versionId="v1", unit="image"), "原图"))
        with patch.dict(os.environ, {"FOLIO_ATM_BENCH_ALLOW_DEEPSEEK": "1"}), patch.object(service, "call") as transport:
            with self.assertRaises(HTTPException) as denied:
                service.answer("question", [picture], images=[(1, "jpeg")])
        self.assertEqual(denied.exception.status_code, 403)
        transport.assert_not_called()

    def test_provider_guard_blocks_unapproved_shared_evidence(self):
        shared = AtmBench(BUCKET, None).author(service.evidence(RAW_SPAN, "private evidence"))
        with patch.dict(os.environ, {"FOLIO_ATM_BENCH_ALLOW_DEEPSEEK": "0"}), patch.object(service, "call") as transport:
            with self.assertRaises(HTTPException) as denied:
                service.answer("question", [shared])
        self.assertEqual(denied.exception.status_code, 403)
        transport.assert_not_called()

    def test_scope_and_old_citations_require_a_current_grant(self):
        with patch.dict(os.environ, {"FOLIO_ATM_BENCH_BUCKET_ID": BUCKET, "FOLIO_ATM_BENCH_USERS": " alice "}):
            self.assertEqual(target_for({"username": "Alice"}), BUCKET)
            self.assertIsNone(target_for({"username": "bob"}))
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(storage=Mock())))
            request.app.state.storage.staging = None
            with patch.object(app, "account", return_value={"username": "bob"}), self.assertRaises(HTTPException) as denied:
                app.shared_library(request)
            self.assertEqual(denied.exception.status_code, 404)
            with TemporaryDirectory() as root:
                state = State(root)
                owner = state.add_user("alice", "test-password-alice", "bktPersonal1")
                chats = Conversations(state)
                chat = chats.create(owner)["id"]
                turn = uuid4().hex
                chats.update(owner, chat, {"scope": "atm-bench"})
                self.assertEqual(chats.begin(owner, chat, turn, "question", BUCKET)["scope"], "atm-bench")
                source = AtmBench(BUCKET, None).author(service.evidence(RAW_SPAN, "old evidence"))
                chats.finish(owner, chat, turn, data={"answer": "old evidence [1]", "cited": [1], "evidence": [source]})
                self.assertIsNotNone(chats.open(owner, chat, BUCKET)["turns"][0]["data"])
                self.assertIsNone(chats.open(owner, chat)["turns"][0]["data"])
                self.assertIsNone(chats.open(owner, chat, "bktSwitched")["turns"][0]["data"])
                follow = uuid4().hex
                allowed = chats.begin(owner, chat, follow, "follow-up", BUCKET, share_atm=True)
                self.assertEqual(allowed["model_history"][-1]["content"], "old evidence [1]")
                self.assertEqual(allowed["history_target"], BUCKET)
                derived = {"answer": "from shared history", "evidence": [], "cited": [], "collectionTarget": BUCKET}
                chats.finish(owner, chat, follow, data=derived)
                self.assertIsNone(chats.open(owner, chat)["turns"][-1]["data"])
                next_turn = chats.begin(owner, chat, uuid4().hex, "follow-up", BUCKET)
                self.assertEqual(next_turn["model_history"], [])
                with self.assertRaises(HTTPException):
                    chats.begin(owner, chat, turn, "question")
