"""Background summaries for versioned library files."""

import json
from pathlib import Path

from fastapi import HTTPException

from . import sheets
from .media import preview_type, visual_sources
from .metrics import add, measure
from .service import CITATION, TEXT_SUFFIXES, answer, evidence

SHEETS = {".xlsx", ".xlsm", ".csv", ".tsv", ".xls", ".ods"}
READABLE_SHEETS = {".xlsx", ".xlsm", ".csv", ".tsv"}


def kind(item):
    suffix = Path(item["name"]).suffix.lower()
    if suffix in SHEETS:
        return "sheet"
    mime = preview_type(item["name"]) or item["type"]
    major = mime.partition("/")[0]
    return major if major in {"audio", "image", "video"} else "document"


STATE_LABELS = {"ready": "可检索", "queued": "等待索引", "indexing": "索引中", "failed": "索引失败", "unsupported": "格式未索引", "unindexed": "未启用索引"}
MAX_VISUAL_BYTES = 6 * 1024 * 1024
MAX_EVIDENCE_CHARS = 24_000

def detail(exc):
    if isinstance(exc.detail, str):
        return exc.detail
    return str(exc.detail.get("message", "上游服务未完成读取"))


def locator(item):
    state = STATE_LABELS.get(item["state"], item["state"])
    return evidence(
        dict(key=item["key"], versionId=item["version"], unit="file"),
        f"文件清单 · {item['name']} · 原件已保存 · {state}", item["name"],
    )


def unpack(entries):
    sources, images = [], []
    seen = set()
    chars_left, image_bytes = MAX_EVIDENCE_CHARS, MAX_VISUAL_BYTES
    for source, img in entries:
        identity = (json.dumps(source["span"], sort_keys=True), source["text"])
        if identity in seen or len(source["text"]) > chars_left or (img and len(img) > image_bytes):
            continue
        seen.add(identity)
        sources.append(source)
        chars_left -= len(source["text"])
        if img:
            image_bytes -= len(img)
            images.append((len(sources), img))
    return sources, images


def bucket_search(lib, query, items, warnings):
    try:
        ranked, notes = lib.locate(query, items)
        warnings.extend(w.get("message", "") for w in notes)
        return ranked
    except HTTPException:
        add("personal_search_failures")
        warnings.append("个人文件库这次没能完成检索。")
        return []


def text_evidence(lib, item, query, spans, warnings):
    suffix = Path(item["name"]).suffix.lower()
    if suffix in READABLE_SHEETS:
        try:
            with measure("sheet"):
                rows = sheets.rows(lib, item, query)
            if rows:
                return rows[:8]
        except HTTPException as exc:
            warnings.append(f"{item['name']} · {detail(exc)}")
    try:
        rows, notes = lib.read(item, spans)
        warnings.extend(w.get("message", "") for w in notes if "没有可读取的文字" not in w.get("message", ""))
        if rows:
            return rows[:12]
        if item["size"] <= 96_000 and (item["type"].startswith("text/") or suffix in TEXT_SUFFIXES):
            return lib.selected_text(item)
    except HTTPException as exc:
        warnings.append(f"{item['name']} · {detail(exc)}")
    return []


def visual_evidence(lib, item, spans, warnings, *, limit, hints=()):
    try:
        return visual_sources(lib, item, spans, limit=limit, hints=hints)
    except HTTPException as exc:
        add("personal_visual_read_failures")
        label = "视频" if kind(item) == "video" else "照片"
        warnings.append(detail(exc) if exc.status_code == 413 else f"这次有{label}没能打开。")
        return []


def make_summary(lib, item):
    limitations = []
    query = "概述该文件的主要话题、内容或可见画面"
    suffix = Path(item["name"]).suffix.lower()
    if kind(item) == "video" or suffix in TEXT_SUFFIXES | READABLE_SHEETS:
        spans = []
    else:
        ranked = bucket_search(lib, query, [item], limitations)
        spans = ranked[0][1] if ranked else []
    text = text_evidence(lib, item, query, spans, limitations)
    pixels = visual_evidence(lib, item, spans, limitations, limit=4 if kind(item) == "video" else 1) if kind(item) in {"image", "video"} else []
    sources, images = unpack([*((s, None) for s in text), *pixels])
    if not sources:
        raise HTTPException(422, "；".join(limitations) or "当前版本缺少可读证据。")
    message, cited = answer("用一到三句话概述此文件实际呈现的主题、场景或动作。", sources, images=images, summary=True)
    if not cited:
        raise HTTPException(422, "当前版本的证据不足以生成摘要。")
    offsets = {i: j for j, i in enumerate(cited, 1)}
    return dict(answer=CITATION.sub(lambda m: f"[{offsets[int(m[1])]}]", message), evidence=[sources[i - 1] for i in cited])
