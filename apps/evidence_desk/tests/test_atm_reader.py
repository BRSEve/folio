import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from fastapi import HTTPException

from apps.evidence_desk import atm_reader, chat
from apps.evidence_desk.atm_bench import AtmBench


class StructuredChatTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "catalog.json"
        self.bench = AtmBench("bktShared", None)
        self.bench.cloud = Mock()
        original = ["video/v.mp4", "image/i.jpg", "image/j.jpg", *(f"email/e{i}.txt" for i in range(11))]
        self.keys = [original[0], "metadata/v.txt", "metadata/i.txt", *original[1:]]
        objects = [{"id": Path(key).stem, "key": key, "version": f"ver_{i}"} for i, key in enumerate(self.keys)]
        self.path.write_text(json.dumps({"bucket": self.bench.bucket, "objects": objects}))
        self.hits = [dict(key=o["key"], versionId=o["version"], rank=i) for i, o in enumerate(objects, 1)]
        self.bench.cloud.search_page.return_value = {"results": self.hits, "warnings": []}
        self.cloud = MagicMock()
        cloud = patch.object(atm_reader, "AtmCloud", return_value=self.cloud)
        cloud.start()
        self.addCleanup(cloud.stop)
        atm_reader.deposited_fields.cache_clear()
        self.addCleanup(atm_reader.deposited_fields.cache_clear)
        env = patch.dict(os.environ, FOLIO_ATM_BENCH_OBJECT_CATALOG=str(self.path),
                         FOLIO_ATM_BENCH_ALLOW_DEEPSEEK="1", DEEPSEEK_API_KEY="test")
        env.start()
        self.addCleanup(env.stop)

    def test_first_hits_complete_records_versions_and_answer(self):
        def original(key, version):
            self.assertIn((key, version), [(h["key"], h["versionId"]) for h in self.hits])
            response = MagicMock()
            mid = Path(key).stem
            response.__enter__.return_value.content = (
                json.dumps({"memory_id": mid, "caption": "full", "ocr_text": "图" * 5200,
                            "tags": ["one"], "city": "Cambridge"}).encode() if key.startswith("metadata/")
                else b"From: sender\n\nUnabridged email.\n"
            )
            return response
        self.cloud.original.side_effect = original
        self.cloud.storage_call.return_value = {"key": "image/j.jpg", "versionId": "ver_4",
                                                "metadata": {"caption": "photo caption"}}
        self.bench.metadata = lambda k, v: {"name": Path(k).name, **({"capturedAt": "2020-01-05"} if k.startswith("video/") else {})}
        reply = {"model": chat.MODEL, "id": "model-reply",
                 "choices": [{"finish_reason": "stop", "message": {"content": " 2020-01-05\n"}}]}
        # v's companion is not a hit. i is found first through its companion.
        self.bench.cloud.search_page.return_value["results"] = [
            dict(h, rank=i) for i, h in enumerate([self.hits[0], *self.hits[2:]], 1)]
        history = [{"role": "user", "content": "Earlier question"}]
        with patch.object(chat, "call", return_value=reply) as model:
            output = chat.ask_library(Mock(), "Which date?", history, bench=self.bench, include_personal=False, share_atm=True)
        self.bench.cloud.search_page.assert_called_once_with("user: Earlier question\nuser: Which date?", result_type="object", limit=50)
        request = model.call_args.kwargs["json"]
        self.assertEqual((request["model"], request["thinking"], request["reasoning_effort"]),
                         ("deepseek-flash", {"type": "enabled"}, "high"))
        self.assertEqual(request["messages"][1], history[0])
        content = json.loads(request["messages"][-1]["content"])
        records = content["memories"]
        ids = ["v", "i", "j", *(f"e{i}" for i in range(7))]
        self.assertEqual([r["memoryId"] for r in records], ids)
        self.assertEqual(output["retrieval"]["selectedMemoryIds"], ids)
        self.assertEqual(len(output["retrieval"]["results"]), len(self.keys) - 1)
        self.assertEqual(records[0]["folioCapturedAt"], "2020-01-05")
        self.assertEqual(records[1]["ocr_text"], "图" * 5200)
        self.assertEqual(records[2], {"memoryId": "j", "caption": "photo caption"})
        self.assertEqual(records[3]["text"], "From: sender\n\nUnabridged email.\n")
        self.assertEqual(output["evidence"][0]["companion"], {"key": "metadata/v.txt", "version": "ver_1"})
        self.assertEqual(output["evidence"][1]["key"], "image/i.jpg")
        self.assertEqual(output["evidence"][-1]["firstRank"], 11)
        self.assertEqual(output["answer"], " 2020-01-05\n")
        self.assertEqual(self.cloud.original.call_count, 9)
        self.assertNotIn("versionId", str(content))
        self.bench.cloud.read_page.assert_not_called()

    def test_route_preserves_atm_query_bytes_and_normalizes_other_scopes(self):
        from apps.evidence_desk import app
        body = app.Question(id="a" * 32, chat="b" * 32, question="  Which date? \n")
        request = Mock()
        chats = request.app.state.chats
        for scope in ("atm-bench", "all", "personal"):
            chats.begin.return_value = {"scope": scope, "file": None, "model_history": []}
            with patch.object(app, "library"), patch.object(app, "target_for", return_value=self.bench.bucket), \
                 patch.object(app, "ask_library", return_value={}) as ask_library:
                app.ask(body, request)
            expected = body.question if scope == "atm-bench" else body.question.strip()
            self.assertEqual(ask_library.call_args.args[1], expected)

    def test_empty_and_version_drift(self):
        self.bench.cloud.search_page.return_value = {"results": []}
        records, sources, audit, _ = atm_reader.retrieve(self.bench, "q", self.path)
        self.assertEqual((records, sources, audit["selectedMemoryIds"]), ([], [], []))
        self.bench.cloud.search_page.return_value = {"results": [dict(self.hits[0], versionId="new")]}
        with self.assertRaises(HTTPException):
            atm_reader.retrieve(self.bench, "q", self.path)
        self.cloud.original.assert_not_called()
