"""The chat path relays the complete ranked page, across media and scopes."""

import json
import os
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException

from apps.evidence_desk import chat
from apps.evidence_desk.atm_bench import AtmBench
from apps.evidence_desk.service import PREFIX


def hit(key, mime, rank):
    span = dict(key=key, versionId="version1", unit="file")
    return dict(key=key, versionId="version1", contentType=mime, spans=[span], rank=rank, score=.75)


class ChatTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, DEEPSEEK_API_KEY="test", FOLIO_ATM_BENCH_ALLOW_DEEPSEEK="1")
        env.start()
        self.addCleanup(env.stop)
        self.lib = Mock()
        self.lib.cloud.key_prefix = PREFIX
        self.lib.cloud.bucket = "personal"
        self.lib.catalog.return_value = []
        self.bench = AtmBench("bktShared12", None)
        self.bench.cloud = Mock(key_prefix=None, bucket=self.bench.bucket)
        self.answer = "  资料不足。\nATM-Bench 命中证据 [2] [99]  "
        self.reply = {"choices": [{"finish_reason": "stop", "message": {"content": self.answer}}]}

    def test_mixed_hits_are_all_forwarded_in_order_and_answer_is_verbatim(self):
        local = hit("desk/" + "a" * 32 + "/photo.png", "image/png", 1)
        item = dict(key="a" * 32, version="b" * 32, name="photo.png",
                    cloud_key=local["key"], cloud_version="version1", capturedAt="2024-01-01T08:15:00Z")
        self.lib.catalog.return_value = [item]
        stale = dict(local, versionId="old")
        self.lib.cloud.search_page.return_value = {"results": [stale, local]}
        img = dict(span=local["spans"][0], raw=dict(contentType="image/png", url="https://example.org/img"))
        self.lib.cloud.read_page.return_value = {"results": [img]}
        shared = [hit("video/v.mp4", "video/mp4", 1), hit("email/n.txt", "text/plain", 2)]
        self.bench.cloud.search_page.return_value = {"results": shared}
        video = dict(span=shared[0]["spans"][0], lines=[{"text": "all lines", "start": 1, "end": 2}],
                     raw=dict(contentType="video/mp4", url="https://example.org/clip"))
        longtext = "Graphon 原文" * 5000
        document = dict(span=shared[1]["spans"][0], text=longtext)
        self.bench.cloud.read_page.return_value = {"results": [video, document]}
        ask_ref = {"ref": "SRC:0001", "key": shared[0]["key"], "versionId": "version1",
                   "span": dict(shared[0]["spans"][0], unit="seconds", start=3, end=5)}
        ask_response = {"answer": "蓝色招牌写着 TORONTO [[SRC:0001]]", "sources": [ask_ref]}
        self.bench.cloud.describe_video.return_value = ask_response
        history = [{"role": "user", "content": "上个问题"}, {"role": "assistant", "content": "上个回答"}]
        with patch.object(chat, "call", return_value=self.reply) as model:
            result = chat.ask_library(self.lib, "有哪些照片？", history, bench=self.bench, share_atm=True)
        query = "user: 上个问题\nassistant: 上个回答\nuser: 有哪些照片？"
        self.lib.cloud.search_page.assert_called_once_with(query, keys=[local["key"]], key_prefix=PREFIX)
        self.bench.cloud.search_page.assert_called_once_with(query, keys=None, key_prefix=None)
        self.assertEqual(self.lib.cloud.read_page.call_args.args[0]["spans"], local["spans"])
        model.assert_called_once()
        messages = model.call_args.kwargs["json"]["messages"]
        self.assertEqual(messages[1:-1], history)
        blocks = messages[-1]["content"]
        rows = [json.loads(b["text"]) for b in blocks[:-1] if b["type"] == "text"]
        self.assertEqual([r["results"] for r in rows if "results" in r], [[local], shared])
        self.assertEqual([r["read"] for r in rows if "read" in r], [img, video, document])
        self.assertEqual(next(b["image_url"]["url"] for b in blocks if b["type"] == "image_url"), img["raw"]["url"])
        self.assertEqual(next(r["folioCapturedAt"] for r in rows if "folioCapturedAt" in r), item["capturedAt"])
        self.assertEqual(result["evidence"][0]["key"], item["key"])
        self.assertEqual(result["evidence"][1]["collectionTarget"], self.bench.bucket)
        self.assertEqual([r["memoryId"] for r in rows if "memoryId" in r], ["v", "n"])
        self.assertEqual([s.get("memoryId") for s in result["evidence"]], [None, "v", "n", "v"])
        self.assertEqual(result["answerFormat"], "plain")
        self.assertEqual(result["answer"], self.answer)
        self.assertEqual(result["cited"], [])
        self.bench.cloud.describe_video.assert_called_once_with(shared[0]["key"], shared[0]["spans"], "有哪些照片？")
        description = next(r for r in rows if "graphonAsk" in r)
        self.assertEqual(description["graphonAsk"], ask_response)
        ref = result["evidence"][description["refMap"]["SRC:0001"] - 1]
        self.assertEqual(ref["span"], ask_ref["span"])
        self.assertFalse(result["warnings"])
        self.assertNotIn("example.org", str(result))
        self.lib.raw_path.assert_not_called()

    def test_atm_sidecar_shares_original_id_and_retains_both_object_ranks(self):
        from apps.evidence_desk.atm_bench import validate_key
        hits = [hit("metadata/movie(0).txt", "text/plain", 1), hit("image/movie(0).jpg", "image/jpeg", 2)]
        self.bench.cloud.validate_key.side_effect = validate_key
        self.bench.cloud.search_page.return_value = {"results": hits, "indexGeneration": "gen_a"}
        self.bench.cloud.read_page.return_value = {"results": [dict(span=h["spans"][0], text="text") for h in hits]}
        with patch.object(chat, "call", return_value=self.reply):
            reply = chat.ask_library(self.lib, "original question", bench=self.bench, include_personal=False, share_atm=True)
        self.lib.cloud.search_page.assert_not_called()
        self.assertEqual(reply["answer"], self.answer)
        self.assertEqual([r["memoryId"] for r in reply["evidence"]], ["movie(0)", "movie(0)"])
        self.assertEqual([r["key"] for r in reply["retrieval"]["results"]], [h["key"] for h in hits])
        self.assertEqual(reply["retrieval"]["target"], self.bench.bucket)
        with self.assertRaises(HTTPException):
            validate_key("metadata/../private.txt")

    def test_selected_file_empty_recall_still_reaches_model(self):
        item = dict(key="a"*32, version="b"*32, name="doc", cloud_key="selected", cloud_version="version1")
        self.lib.cloud.search_page.return_value = {"results": [], "warnings": [{"message": "empty"}]}
        with patch.object(chat, "call", return_value=self.reply) as model:
            result = chat.ask_library(self.lib, "列出所有文件", item=item)
        self.lib.catalog.assert_not_called()
        self.lib.cloud.search_page.assert_called_once_with("列出所有文件", keys=["selected"], key_prefix=PREFIX)
        self.lib.cloud.read_page.assert_not_called()
        model.assert_called_once()
        self.assertEqual(result["answer"], self.answer)

    def test_no_shared_egress_without_grant(self):
        with patch.dict(os.environ, FOLIO_ATM_BENCH_ALLOW_DEEPSEEK="0"), patch.object(chat, "call") as model:
            with self.assertRaises(HTTPException):
                chat.ask_library(self.lib, "q", bench=self.bench, include_personal=False, share_atm=True)
        self.bench.cloud.search_page.assert_not_called()
        model.assert_not_called()

    def test_all_read_continuations_and_invalid_versions(self):
        span = hit("email/a", "text/plain", 1)["spans"][0]
        continuation = {"spans": [dict(span, unit="chars", start=100, end=200)],
                        "include": ["text", "raw"], "delivery": "url"}
        first = {"results": [{"span": span, "text": "a"}], "next": continuation}
        second = {"results": [{"span": continuation["spans"][0], "text": "b"}]}
        cloud = self.bench.cloud
        cloud.read_page.side_effect = [first, second]
        self.assertEqual([row["text"] for row in chat.read_parts(cloud, [span])], ["a", "b"])
        cloud.read_page.side_effect = [{"results": [{"span": dict(span, versionId="old")}]}]
        with self.assertRaises(HTTPException):
            list(chat.read_parts(cloud, [span]))

    def test_documents_and_audio_use_unchanged_bytes_in_deepseek_adapters(self):
        from unittest.mock import MagicMock
        for mime, kind in (("application/pdf", "file"), ("audio/vnd.wave", "text")):
            with self.subTest(mime=mime):
                result = {"id": "file-api-test"} if kind == "file" else {"text": "audio transcript"}
                response = MagicMock(status_code=200, content=b"sample bytes")
                response.__enter__.return_value = response
                with patch.object(chat.requests, "get", return_value=response), patch.object(chat, "call", return_value=result) as send:
                    block, note = chat.native_attachment(
                        dict(contentType=mime, sizeBytes=len(response.content), url="https://example.org/signed"),
                        "original", "test",
                    )
                self.assertIsNone(note)
                self.assertEqual(block["type"], kind)
                self.assertEqual(send.call_args.kwargs["files"]["file"][1], response.content)
                if kind == "file":
                    self.assertEqual(block["file_id"], result["id"])
                    self.assertEqual(send.call_args.kwargs["data"]["expires_after[seconds]"], "3600")
                else:
                    self.assertEqual(json.loads(block["text"]), result)

    def test_graphon_and_model_failure_do_not_become_saved_answers(self):
        self.lib.cloud.search_page.side_effect = HTTPException(502, "Graphon Search failed")
        with patch.object(chat, "call") as model, self.assertRaises(HTTPException):
            chat.ask_library(self.lib, "q")
        model.assert_not_called()
        self.lib.cloud.search_page.side_effect = None
        self.lib.cloud.search_page.return_value = {"results": []}
        with patch.object(chat, "call", return_value={"choices": []}), self.assertRaises(HTTPException):
            chat.ask_library(self.lib, "q")
