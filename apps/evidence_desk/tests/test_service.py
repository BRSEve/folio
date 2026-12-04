"""Offline checks for evidence boundaries and partial upstream failures."""

import json
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException

from apps.evidence_desk import service


class EvidenceTests(unittest.TestCase):
    def test_listed_metadata_checks_the_complete_key(self):
        lib = object.__new__(service.Library)
        key = "desk/" + "a" * 32 + "/clip.mp4"
        row = {"kind": "object", "key": key, "versionId": "v1", "sizeBytes": "6",
               "contentType": "video/mp4", "createdAt": "2026-01-01", "indexing": {"state": "ready"}}
        with patch.object(lib, "storage_call", return_value={"items": [dict(row, key=key + ".extra"), row]}) as listing:
            self.assertEqual(lib.listed_metadata(key)["version"], "v1")
        listing.assert_called_once_with("GET", "/objects", params={"prefix": key, "limit": 20})

    def setUp(self):
        self.lib = object.__new__(service.Library)
        self.lib.bucket = "test-bucket"
        self.lib.api = "https://test.invalid"
        self.lib.token = "test-token"
        self.key = "desk/" + "a" * 32 + "/交接单.txt"
        self.span = {
            "key": self.key,
            "versionId": "version1",
            "unit": "chars",
            "start": 0,
            "end": 8,
        }

    def test_ranked_spans_read_once_and_invalid_results_excluded(self):
        other = dict(self.span, key="private/other.txt")
        search = {
            "results": [
                {"key": self.key, "spans": [self.span, self.span]},
                {"key": other["key"], "spans": [other]},
            ]
        }
        reads = {
            "results": [
                {"span": self.span, "text": "蓝色器材柜"},
                {"span": other, "text": "其他文件"},
            ]
        }
        with patch.object(service, "call", side_effect=[search, reads]) as request:
            sources, _ = self.lib.search("在哪个柜子？")
        self.assertEqual(request.call_args_list[0].kwargs["json"]["keyPrefix"], "desk/")
        self.assertEqual(request.call_args_list[1].kwargs["json"]["spans"], [self.span])
        self.assertEqual(sources, [service.evidence(self.span, "蓝色器材柜")])

    def test_no_result_skips_read_and_model(self):
        with patch.object(
            service,
            "call",
            return_value={"results": [], "warnings": [{"code": "index_empty"}]},
        ) as request:
            sources, warnings = self.lib.search("问题")
            self.assertEqual(service.answer("问题", sources)[1], [])
        self.assertEqual(request.call_count, 1)
        self.assertEqual(warnings[0]["code"], "index_empty")

    def test_unavailable_span_shows_warning(self):
        search = {"results": [{"key": self.key, "spans": [self.span]}]}
        reads = {
            "results": [{"span": self.span, "error": {"code": "content_unavailable"}}]
        }
        with patch.object(service, "call", side_effect=[search, reads]):
            sources, warnings = self.lib.search("问题")
        self.assertFalse(sources)
        self.assertTrue(warnings)

    def test_refuses_fabricated_citation_and_ungrounded_answer(self):
        sources = [service.evidence(self.span, "证据")]
        with patch.dict(service.os.environ, {"DEEPSEEK_API_KEY": "test"}):
            for bad in ("答案[2]", "没有引用", "其他[0]"):
                choice = {"message": {"content": bad}, "finish_reason": "stop"}
                with patch.object(
                    service, "call", return_value={"choices": [choice]}
                ), self.assertRaises(HTTPException):
                    service.answer("问题", sources)

    def test_model_receives_only_supplied_text_and_reports_cited_ids(self):
        sources = [service.evidence(self.span, "北堤")]
        choice = {"message": {"content": "北堤[1][1]"}, "finish_reason": "stop"}
        with patch.dict(service.os.environ, {"DEEPSEEK_API_KEY": "test"}), patch.object(
            service, "call", return_value={"choices": [choice]}
        ) as request:
            message, ids = service.answer("地点", sources)
        payload = request.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(
            json.loads(payload["messages"][-1]["content"])["evidence"][0]["text"],
            "北堤",
        )
        self.assertEqual((message, ids), ("北堤[1][1]", [1]))

    def test_quota_error_is_explicit(self):
        response = Mock(status_code=403)
        response.json.return_value = {
            "error": {
                "code": "plan_limit_reached",
                "message": "quota",
                "details": {"resetsAt": "2026-12-23"},
            }
        }
        with patch.object(
            service.requests, "request", return_value=response
        ), self.assertRaises(HTTPException) as caught:
            service.call("POST", self.lib.api, "test-token", provider="Graphon Search")
        self.assertEqual(caught.exception.detail["resetsAt"], "2026-12-23")

    def test_file_validation_and_version_guard(self):
        with self.assertRaises(HTTPException):
            service.check_key("../foreign/file")
        with self.assertRaises(HTTPException):
            self.lib.upload("empty.txt", 0, "text/plain")
        with patch.object(
            self.lib, "metadata", return_value={"version": "new"}
        ), patch.object(self.lib, "storage_call") as store:
            with self.assertRaises(HTTPException) as caught:
                self.lib.remove(self.key, "old")
            self.assertEqual(caught.exception.status_code, 409)
            store.assert_not_called()


if __name__ == "__main__":
    unittest.main()
