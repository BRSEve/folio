import io
import unittest
from unittest.mock import Mock, MagicMock, patch
from openpyxl import Workbook
from fastapi import HTTPException
from apps.evidence_desk import library_qa as qa
from apps.evidence_desk import sheets, service


def item(i, ext="mp4"):
    name = f"asset{i}.{ext}"
    return dict(
        key="desk/" + f"{i:032x}" + "/" + name,
        name=name,
        version="v1",
        type="video/mp4",
        state="ready",
        size=40,
    )


class LibraryTests(unittest.TestCase):
    def test_all_pages_and_failed_summary_are_counted(self):
        lib = Mock()
        files = [item(i) for i in range(11)]
        lib.files.side_effect = [
            dict(files=files[:7], nextCursor="more"),
            dict(files=files[7:], nextCursor=None),
        ]
        lib.search.return_value = ([], [])

        def read(lib, f, *args):
            if f == files[8]:
                return [], ["解码失败"]
            return [(qa.locator(f), None)], []

        with patch.object(
            qa,
            "plan",
            return_value={
                "intent": "summarize",
                "legs": [{"kind": "video", "query": "summary"}],
            },
        ), patch.object(qa, "collect", side_effect=read), patch.object(
            qa, "answer", return_value=("片段内容 [1]", [1])
        ):
            response = qa.ask_library(lib, "分别讲了什么", [])
        self.assertEqual(len(response["coverage"]), 11)
        self.assertIn("已摘要 10 个，未完成 1 个", response["answer"])
        self.assertIn("解码失败", response["coverage"][8]["status"])
        self.assertEqual(
            response["evidence"][response["cited"][-1] - 1]["key"], files[-1]["key"]
        )

    def test_cursor_cycle_never_reports_total(self):
        lib = Mock()
        lib.files.return_value = {"files": [], "nextCursor": "repeated"}
        with self.assertRaises(HTTPException):
            qa.inventory(lib)

    def test_row_preserves_coordinates_headers_and_number_format(self):
        w = Workbook()
        ws = w.active
        ws.title = "Costs"
        ws.append(["Project", "Value (USD)"])
        ws.append(["P", 405.25])
        ws["B2"].number_format = '"$"#,##0.00'
        buf = io.BytesIO()
        w.save(buf)
        data = buf.getvalue()
        lib = Mock()
        lib.original.return_value = MagicMock()
        lib.original.return_value.__enter__.return_value.iter_content.return_value = [
            data
        ]
        f = dict(item(0, "xlsx"), size=len(data))
        result = sheets.rows(lib, f, "P 405")
        row = next(r for r in result if r["span"]["cells"] == "A2:B2")
        self.assertIn("B2 Value (USD) = 405.25", row["text"])
        self.assertIn('"$"', row["text"])
        self.assertEqual(row["span"]["sheet"], "Costs")
        lib.original.assert_called_once_with(f["key"], "v1")

    def test_action_window_is_adjacent_and_pinned(self):
        from apps.evidence_desk.service import evidence, transition_answer

        def frame(k, v, t):
            return evidence(dict(key=k, versionId=v, unit="frame", start=t), "画面")

        a, b = item(1)["key"], item(2)["key"]
        frames = [
            frame(a, "v1", 4),
            frame(a, "v1", 4.5),
            frame(a, "v1", 5),
            frame(b, "v1", 4.5),
            frame(a, "v2", 4.5),
        ]

        def interpret(right):
            return transition_answer(
                {
                    "windows": [
                        dict(
                            before=1,
                            after=right,
                            before_seen="在桌面",
                            after_seen="离开桌面",
                        )
                    ],
                    "other": "",
                },
                frames,
            )

        self.assertIn("4–4.5 秒", interpret(2))
        for invalid in (0, 1, 3, 4, 5, 6):
            self.assertEqual(interpret(invalid), "资料不足。")

    def test_speech_line_times_survive_broader_search_span(self):
        lib = object.__new__(service.Library)
        lib.api, lib.bucket, lib.token = "test", "bucket", "unused"
        span = dict(
            key=item(3, "wav")["key"], versionId="v1", unit="seconds", start=0, end=30
        )
        hits = {"results": [{"key": span["key"], "spans": [span]}]}
        read = {
            "results": [
                {
                    "span": span,
                    "text": "speech",
                    "lines": [{"start": 4.2, "end": 6.4, "text": "A budget"}],
                }
            ]
        }
        with patch("apps.evidence_desk.service.call", side_effect=[hits, read]):
            result, _ = lib.search("budget")
        self.assertEqual(result[0]["span"], dict(span, start=4.2, end=6.4))

    def test_both_clauses_survive_list_classification(self):
        import json

        response = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "intent": "list",
                                "legs": [{"kind": "video", "query": "视频"}],
                            }
                        )
                    }
                }
            ]
        }
        with patch.object(qa, "call", return_value=response), patch.dict(
            "os.environ", {"DEEPSEEK_API_KEY": "test"}
        ):
            self.assertEqual(
                qa.plan("现在有哪些视频？每个的内容是什么？", [])["intent"], "summarize"
            )
            self.assertEqual(qa.plan("现在共有几个视频？", [])["intent"], "list")

    def test_action_referent_does_not_request_timing(self):
        import json

        response = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "intent": "find",
                                "action_start": True,
                                "legs": [{"kind": "video", "query": "person"}],
                            }
                        )
                    }
                }
            ]
        }
        with patch.object(qa, "call", return_value=response), patch.dict(
            "os.environ", {"DEEPSEEK_API_KEY": "test"}
        ):
            self.assertFalse(qa.plan("拿起杯子的人叫什么名字？", [])["action_start"])
            self.assertTrue(qa.plan("什么时候拿起杯子？", [])["action_start"])
