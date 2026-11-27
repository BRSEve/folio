"""Read versioned spreadsheet rows with coordinates and original number formats."""

import csv
import re
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import ZipFile, BadZipFile

from fastapi import HTTPException
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from defusedxml.common import DefusedXmlException

from .service import evidence


def rows(lib, item, query):
    ceiling = 12 * 1024 * 1024
    if item["size"] > ceiling:
        raise HTTPException(413, "原表超过 12 MiB 解析上限。")
    with lib.original(item["key"], item["version"]) as response:
        raw = BytesIO()
        for block in response.iter_content(65536):
            raw.write(block)
            if raw.tell() > ceiling:
                raise HTTPException(413, "原表超过 12 MiB。")
    if raw.tell() != item["size"]:
        raise HTTPException(502, "未读到完整原表。")
    raw.seek(0)
    book = None
    try:
        suffix = Path(item["key"]).suffix.lower()
        if suffix in {".csv", ".tsv"}:
            reader = csv.reader(
                StringIO(raw.read().decode("utf-8-sig")),
                delimiter="\t" if suffix == ".tsv" else ",",
            )
            sheets = [("CSV", ([(v, "") for v in row] for row in reader))]
        else:
            with ZipFile(raw) as z:
                if (
                    sum(f.file_size for f in z.infolist()) > 64 * 1024**2
                    or len(z.infolist()) > 2000
                ):
                    raise HTTPException(413, "解压后的工作簿过大。")
            book = load_workbook(raw, read_only=True, data_only=True, keep_links=False)

            def values(ws):
                for row in ws.iter_rows():
                    yield [(c.value, c.number_format or "") for c in row]

            sheets = [(ws.title, values(ws)) for ws in book.worksheets]
        ranked = []
        count = 0
        terms = re.findall(r"[a-z0-9]+|[\u3400-\u9fff]", query.lower())
        for title, records in sheets:
            header = None
            for number, cells in enumerate(records, 1):
                count += 1
                if count > 20000 or len(cells) > 256:
                    raise HTTPException(413, "工作簿超过 20,000 行或 256 列解析上限。")
                if not any(v is not None and v != "" for v, _ in cells):
                    continue
                if header is None:
                    header = [str(v or "") for v, _ in cells]
                parts = []
                for j, (v, fmt) in enumerate(cells):
                    if v is None or v == "":
                        continue
                    label = header[j] if j < len(header) else ""
                    fmt = f"（格式 {fmt}）" if fmt not in ("", "General") else ""
                    parts.append(
                        f"{get_column_letter(j + 1)}{number} {label} = {v}{fmt}"
                    )
                text = f"{title} · " + " | ".join(parts)
                score = sum(text.lower().count(t) for t in set(terms))
                span = dict(
                    key=item["key"],
                    versionId=item["version"],
                    unit="cells",
                    sheet=title,
                    cells=f"A{number}:{get_column_letter(len(cells))}{number}",
                )
                ranked.append((score, count, evidence(span, text[:4500])))
                if len(ranked) > 64:
                    ranked = sorted(ranked, key=lambda r: (-r[0], r[1]))[:24]
        return [r[2] for r in sorted(ranked, key=lambda r: (-r[0], r[1]))[:24]]
    except (
        BadZipFile,
        UnicodeError,
        SyntaxError,
        IndexError,
        InvalidFileException,
        ValueError,
        KeyError,
        DefusedXmlException,
        csv.Error,
    ) as exc:
        raise HTTPException(422, "无法解析此版本的工作簿或 UTF-8 表格。") from exc
    finally:
        if book:
            book.close()
