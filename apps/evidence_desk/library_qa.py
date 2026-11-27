"""Plan a question, enumerate the library, and collect version-bound evidence."""

import json
import os
import re
from pathlib import Path
from itertools import zip_longest

from requests import RequestException
from fastapi import HTTPException
from . import sheets
from .media import preview_type, visual_sources
from .service import CITATION, MODEL, MODEL_LABEL, TEXT_SUFFIXES, answer, call, evidence

KINDS = {"any", "document", "sheet", "image", "video", "audio"}
SHEETS = {".xlsx", ".xlsm", ".csv", ".tsv", ".xls", ".ods"}
READABLE_SHEETS = {".xlsx", ".xlsm", ".csv", ".tsv"}


def kind(item):
    suffix = Path(item["name"]).suffix.lower()
    if suffix in SHEETS:
        return "sheet"
    mime = preview_type(item["key"]) or item["type"]
    major = mime.partition("/")[0]
    return major if major in {"audio", "image", "video"} else "document"


def plan(question, history):
    prompt = """为私有文件库制定取证计划。返回 JSON 对象，字段 intent、legs、action_start。action_start 是布尔值，只在用户要定位可见动作发生或开始的时刻时设为 true。
intent 只能为 list（列出文件、清点文件总数）、summarize（枚举每个文件并逐项概述）、find（按内容找答案、查找匹配某个条件的文件、比较或追问）。
对 find 按独立取证对象拆成查询，同一画面的附带问题合并，比较双方要分别查找；用 history 只消解指代。
legs 是一到四个对象，每个有 kind 和 query。kind 只能是 any, document, sheet, image, video, audio。
没有指定或暗示载体时用 any；文档与表格属于不同类别。query 保留原问题的重要实体、原文数字、编号、关键词；只写本方需要的证据。
不要回答问题，不得假设文件名、事实或种类。"""
    result = call(
        "POST",
        "https://api.deepseek.com/chat/completions",
        os.environ["DEEPSEEK_API_KEY"],
        provider="DeepSeek 取证计划",
        json={
            "model": MODEL,
            "thinking": {"type": "disabled"},
            "response_format": {"type": "json_object"},
            "max_tokens": 700,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": prompt},
                {
                    "role": "user",
                    "content": json.dumps(
                        {"question": question, "history": history}, ensure_ascii=False
                    ),
                },
            ],
        },
    )
    try:
        data = json.loads(result["choices"][0]["message"]["content"])
        if (
            data["intent"] not in {"list", "summarize", "find"}
            or not 1 <= len(data["legs"]) <= 4
        ):
            raise ValueError
        for leg in data["legs"]:
            if (
                leg["kind"] not in KINDS
                or not isinstance(leg["query"], str)
                or not leg["query"].strip()
            ):
                raise ValueError
            leg["query"] = leg["query"][:4000]
        # A mixed request to list AND summarize must not lose its second clause.
        if (
            data["intent"] == "list"
            and re.search(
                r"每[个位张份段条]|逐[个项份]|各自|分别|\beach\b", question, re.I
            )
            and re.search(
                r"讲[的了述]|内容|概要|概述|摘要|总结|介绍|summari[sz]|summary|what.*about",
                question,
                re.I,
            )
        ):
            data["intent"] = "summarize"
        if any(leg["kind"] == "video" for leg in data["legs"]) and re.search(
            r"什么时候.{0,10}开始|何时开始|动作起点|开始.{0,6}时间|when.{0,35}(start|begin)",
            question,
            re.I,
        ):
            data["action_start"] = True
        # Mentioning an action to identify a person does not request its onset.
        if data.get("action_start") and not re.search(
            r"何时|什么时候|时间|时刻|起点|开始.{0,5}秒|哪.{0,4}(秒|分钟|一刻|一帧|个片段)|几分|几秒|对应片段|定位|\b(when|time|timestamp|second|moment|clip|onset)\b",
            question,
            re.I,
        ):
            data["action_start"] = False
        return data
    except (ValueError, IndexError, KeyError, TypeError) as exc:
        raise HTTPException(502, "取证计划无法解析，请重试。") from exc


def inventory(lib):
    files = {}
    seen = set()
    cursor = None
    while True:
        page = lib.files(cursor)
        for item in page["files"]:
            files[item["key"]] = item
        cursor = page.get("nextCursor")
        if not cursor:
            return list(files.values())
        if cursor in seen:
            raise HTTPException(502, "文件清单分页中断，无法确认总数。")
        seen.add(cursor)


def locator(item):
    return evidence(
        dict(key=item["key"], versionId=item["version"], unit="file"),
        f"文件清单 · {item['name']} · {kind(item)} · 索引 {item['state']}",
    )


def detail(exc):
    if isinstance(exc.detail, str):
        return exc.detail
    return str(exc.detail.get("message", "上游服务未完成读取"))


def collect(lib, item, query, text, spans, *, include_pixels=True):
    """Return (source, optional pixels) pairs; never silently replace an old version."""
    entries = [(s, None) for s in text]
    suffix = Path(item["key"]).suffix.lower()
    warnings = []
    try:
        if suffix in READABLE_SHEETS:
            cells = sheets.rows(lib, item, query)
            entries = [(s, None) for s in cells] + entries
        elif include_pixels and (preview_type(item["key"]) or "").startswith(
            ("image/", "video/")
        ):
            entries.extend(visual_sources(lib, item, spans))
        elif not entries and suffix in TEXT_SUFFIXES and item["size"] <= 96000:
            entries.extend((s, None) for s in lib.selected_text(item["key"], item))
    except (RequestException, OSError):
        warnings.append("读取原件中断。")
    except HTTPException as exc:
        warnings.append(detail(exc))
    return entries, warnings


def unpack(entries):
    return [s for s, _ in entries], [
        (i, img) for i, (_, img) in enumerate(entries, 1) if img
    ]


def result(message, sources, warnings, coverage, model=True):
    return dict(
        answer=message,
        evidence=sources,
        cited=list(
            dict.fromkeys(
                int(i) for i in CITATION.findall(message) if 1 <= int(i) <= len(sources)
            )
        ),
        warnings=[{"message": w} for w in dict.fromkeys(warnings)],
        coverage=coverage,
        mode="search",
        model=MODEL_LABEL if model else None,
    )


def enumerate_answer(lib, items, intent, question, history):
    sources = []
    lines = []
    coverage = []
    summarized = 0
    for item in items:
        scope = locator(item)
        sources.append(scope)
        pos = len(sources)
        row = f"{item['name']} [{pos}]"
        status = "已列出"
        if intent == "summarize":
            try:
                spans = []
                try:
                    text, _ = lib.search(question, item["key"], item["version"], spans)
                except HTTPException:
                    text = []
                entries, problems = collect(lib, item, question, text, spans)
                if not entries:
                    raise HTTPException(
                        422,
                        "；".join(problems)
                        or f"未取得可读内容（索引 {item['state']}）。",
                    )
                local, images = unpack(entries)
                summary, ids = answer(
                    "直接观察提供的画面、转写或正文，用一到三句话概述这份文件实际呈现的场景、动作或主题。",
                    local,
                    history,
                    images,
                    summary=True,
                )
                if not ids:
                    raise HTTPException(422, "现有证据不足以生成摘要。")
                offsets = {}
                for i in ids:
                    sources.append(local[i - 1])
                    offsets[i] = len(sources)
                row += " — " + CITATION.sub(
                    lambda m: f"[{offsets[int(m[1])]}]", summary
                )
                if problems:
                    row += "（部分读取受限：" + "；".join(problems) + "）"
                summarized += 1
                status = "已摘要"
            except HTTPException as exc:
                status = "未完成：" + detail(exc)
                row += " — " + status
        coverage.append(dict(key=item["key"], version=item["version"], status=status))
        lines.append(row)
    heading = f"共 {len(items)} 个文件。"
    if intent == "summarize":
        heading += f"已摘要 {summarized} 个，未完成 {len(items) - summarized} 个。"
    return result(
        "\n".join([heading, *lines]),
        sources,
        [],
        coverage,
        model=intent == "summarize" and summarized > 0,
    )


def ask_library(lib, question, history):
    route = plan(question, history)
    files = inventory(lib)
    kinds = {leg["kind"] for leg in route["legs"]}
    if route["intent"] != "find":
        items = [f for f in files if "any" in kinds or kind(f) in kinds]
        return enumerate_answer(lib, items, route["intent"], question, history)
    entries = []
    warnings = []
    coverage = []
    encoded_bytes = 0
    visual_reads = set()
    seen = set()
    for leg in route["legs"]:
        candidates = [
            f for f in files if leg["kind"] == "any" or kind(f) == leg["kind"]
        ]
        if not candidates:
            warnings.append(f"{leg['query']}：清单没有相应类型的文件。")
            continue
        by_key = {f["key"]: f for f in candidates}
        spans = []
        text = []
        rank_groups = []
        batches = (
            [None]
            if leg["kind"] == "any"
            else [candidates[i : i + 50] for i in range(0, len(candidates), 50)]
        )
        for batch in batches:
            matches = []
            try:
                hits, notes = lib.search(
                    leg["query"],
                    matched_spans=matches,
                    keys=[f["key"] for f in batch] if batch else None,
                    limit=20,
                )
                valid = [
                    s
                    for s in matches
                    if s["key"] in by_key
                    and s["versionId"] == by_key[s["key"]]["version"]
                ]
                spans.extend(valid)
                rank_groups.append(list(dict.fromkeys(s["key"] for s in valid)))
                text.extend(
                    s
                    for s in hits
                    if s["key"] in by_key
                    and s["version"] == by_key[s["key"]]["version"]
                )
                warnings.extend(
                    w["message"]
                    for w in notes
                    if w.get("message") and "没有可读取的文字" not in w["message"]
                )
            except HTTPException as exc:
                warnings.append(detail(exc))
        keys = list(
            dict.fromkeys(k for ranks in zip_longest(*rank_groups) for k in ranks if k)
        )
        if leg["kind"] != "any" or not keys:
            keys.extend(k for k in by_key if k not in keys)
        if len(keys) > 6:
            warnings.append(f"{leg['query']}：本次读取 {len(keys)} 个候选中的前 6 个。")
        chars_left = 60000
        for key in keys[:6]:
            item = by_key[key]
            matched = [s for s in spans if s["key"] == key]
            anchors = tuple(
                sorted({s["start"] for s in matched if s.get("unit") == "seconds"})
            )
            visual_id = (key, item["version"], anchors)
            local, problems = collect(
                lib,
                item,
                leg["query"],
                [s for s in text if s["key"] == key][:24],
                matched,
                include_pixels=visual_id not in visual_reads,
            )
            if any(img for _, img in local):
                visual_reads.add(visual_id)
            used = 0
            for source, img in local:
                identity = json.dumps(source["span"], sort_keys=True) + source["text"]
                if identity in seen:
                    continue
                if len(source["text"]) > chars_left:
                    problems.append("本项查询的文字输入已达上限。")
                    continue
                if img and encoded_bytes + len(img) > 32 * 1024 * 1024:
                    problems.append("本次视觉输入已达到 32 MiB。")
                    continue
                seen.add(identity)
                entries.append((source, img))
                chars_left -= len(source["text"])
                encoded_bytes += len(img) if img else 0
                used += 1
            if not local and visual_id not in visual_reads:
                problems.append(f"没有可读证据，索引状态 {item['state']}。")
            warnings.extend(item["name"] + "：" + p for p in dict.fromkeys(problems))
            coverage.append(dict(key=key, version=item["version"], sources=used))
    sources, images = unpack(entries)
    message, _ = answer(
        question,
        sources,
        history,
        images,
        gaps=warnings,
        action_start=route.get("action_start") is True
        and any(s["span"]["unit"] == "frame" for s in sources),
    )
    if warnings and not sources:
        message += " " + " ".join(dict.fromkeys(warnings))
    return result(message, sources, warnings, coverage, model=bool(sources))
