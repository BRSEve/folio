import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, MagicMock, patch
from openpyxl import Workbook
from fastapi import HTTPException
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
        f = dict(item(0, "xlsx"), size=len(data))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "original"
            path.write_bytes(data)
            lib.raw_path.return_value = path
            result = sheets.rows(lib, f, "P 405")
        row = next(r for r in result if r["span"]["cells"] == "A2:B2")
        self.assertIn("B2 Value (USD) = 405.25", row["text"])
        self.assertIn('"$"', row["text"])
        self.assertEqual(row["span"]["sheet"], "Costs")
        lib.raw_path.assert_called_once_with(f)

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
