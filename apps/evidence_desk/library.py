"""An authenticated user's catalog, local originals and Cloud search scope."""

from functools import cached_property
from pathlib import Path
import os

from fastapi import HTTPException

from .metrics import measure
from .service import Library, TEXT_SUFFIXES, evidence


class UserLibrary:
    def __init__(self, state, user):
        self.state = state
        self.owner = user["id"]
        self.bucket = user["bucket"]
        self.username = user.get("username", "")

    @cached_property
    def cloud(self):
        if self.bucket == os.getenv("FOLIO_ATM_BENCH_BUCKET_ID", "").strip():
            raise HTTPException(409, "个人文件库需要独立于 ATM-Bench 的桶。")
        return Library(self.bucket)

    def catalog(self):
        with measure("inventory"):
            return [self.item(row) for row in self.state.versions(self.owner)]

    def item(self, row):
        return dict(
            self.state.public(row), cloud_key=row["cloud_key"], cloud_version=row["cloud_version"],
            summary_data=row["summary_data"],
        )

    def metadata(self, key, version=None):
        return self.item(self.state.version(self.owner, key, version))

    def raw_path(self, item):
        return self.state.original_path(self.owner, item["key"], item["version"])

    def frame_dir(self, item):
        return self.state.cache_dir(self.owner, item["version"])

    def locate(self, query, candidates, limit=12):
        by_key = {item["cloud_key"]: item for item in candidates if item["cloud_version"] and item["state"] == "ready"}
        if not by_key:
            return [], []
        # Unrestricted queries still address this account's private bucket. Match the
        # catalog before any read-spans or original read, including historical hits.
        keys = list(by_key) if len(by_key) <= 50 else None
        spans, warnings = self.cloud.locate(query, keys=keys, limit=limit)
        matches = {}
        for span in spans:
            item = by_key.get(span["key"])
            if item and item["cloud_version"] == span["versionId"]:
                matches.setdefault(span["key"], (item, []))[1].append(span)
        return list(matches.values()), warnings

    def read(self, item, spans):
        allowed = [s for s in spans if (s["key"], s["versionId"]) == (item["cloud_key"], item["cloud_version"])]
        rows, warnings = self.cloud.read_spans(allowed[:8]) if allowed else ([], [])
        return [
            evidence(
                {**s["span"], "key": item["key"], "versionId": item["version"]},
                s["text"], item["name"],
            )
            for s in rows
        ], warnings

    def selected_text(self, item):
        if not (item["type"].startswith("text/") or Path(item["name"]).suffix.lower() in TEXT_SUFFIXES):
            raise HTTPException(415, "文件精读支持 UTF-8 文本。")
        if item["size"] > 96_000:
            raise HTTPException(413, "文件精读上限为 96 KB，请使用全库检索定位片段。")
        try:
            text = self.raw_path(item).read_text(encoding="utf-8-sig")
        except UnicodeError:
            raise HTTPException(415, "文件精读需要 UTF-8 编码。") from None
        if len(text) > 24000:
            raise HTTPException(413, "文件超过 24,000 字，请使用全库检索定位片段。")
        span = dict(key=item["key"], versionId=item["version"], unit="chars", start=0, end=len(text))
        return [evidence(span, text, item["name"])] if text.strip() else []
