"""Read-only access to the workspace's original ATM-Bench assets."""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import cached_property, lru_cache
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
import math
import json
import os
import re

from fastapi import HTTPException
from requests import RequestException

from .media import preview_type, visual_sources
from .metrics import add, measure
from .service import Library

TITLE = "ATM-Bench"
PREFIXES = {"document": "email/", "image": "image/", "video": "video/"}
MAX_VISUAL_OBJECT = 64 * 1024 * 1024
MAX_VIDEO_DOWNLOAD = 64 * 1024 * 1024
VIDEO_REVIEW_SECONDS = 42
VIDEO_REVIEW_LIMIT = 2
FRAME_CACHE_LIMIT = 64
FRAME_CACHE_SECONDS = 600
VERSION = r"^[A-Za-z0-9_.-]{1,160}$"
frame_cache = OrderedDict()
frame_cache_lock = Lock()


@lru_cache(maxsize=4)
def local_catalog(path, modified):
    catalog = json.loads(path.read_text(encoding="utf-8"))
    return catalog["bucket"], Path(catalog["root"]).resolve(strict=True), catalog["versions"]


def target_for(user):
    bucket = os.getenv("FOLIO_ATM_BENCH_BUCKET_ID", "").strip()
    usernames = {name.strip().lower() for name in os.getenv("FOLIO_ATM_BENCH_USERS", "").split(",")}
    name = user.get("username")
    if name and isinstance(name, str) and re.fullmatch(r"bkt[a-zA-Z0-9_-]{5,100}", bucket) and name.lower() in usernames:
        return bucket
    return None


def validate_key(key):
    if isinstance(key, str) and re.fullmatch(r"metadata/[^/\\\x00-\x1f\x7f]{1,995}\.txt", key):
        return key
    if not isinstance(key, str) or not re.fullmatch(r"(?:email|image|video)/[^\\\x00-\x1f\x7f]{1,1000}", key):
        raise HTTPException(400, "无效的 ATM-Bench 文件标识。")
    if any(part in {"", ".", ".."} for part in key.split("/")):
        raise HTTPException(400, "无效的 ATM-Bench 文件标识。")
    return key


def validate_version(version):
    if not isinstance(version, str) or not re.fullmatch(VERSION, version):
        raise HTTPException(400, "无效的 ATM-Bench 版本标识。")
    return version


class AtmCloud(Library):
    key_prefix = None
    validate_key = staticmethod(validate_key)
    timeout = (12, 30)

    def storage_call(self, method, path, **kwargs):
        if method != "GET" and not (
            method == "POST" and path == "/presign" and kwargs.get("json", {}).get("operation") == "GetObject"
        ):
            raise HTTPException(403, "ATM-Bench 为只读文件库。")
        return super().storage_call(method, path, **kwargs)


class AtmBench:
    def __init__(self, bucket, staging, owner=None):
        self.bucket = bucket
        self.staging = staging
        self.owner = owner
        self.temp = None
        self.video_byte_limits = {}
        self.deadline = None

    @cached_property
    def cloud(self):
        return AtmCloud(self.bucket)

    def close(self):
        if self.temp:
            self.temp.cleanup()
            self.temp = None

    def author(self, source):
        return dict(source, collection=TITLE, collectionTarget=self.bucket)

    def files(self, kind, cursor):
        params = {"limit": 60}
        if kind in PREFIXES:
            params["prefix"] = PREFIXES[kind]
        if cursor:
            params["cursor"] = cursor
        response = self.cloud.storage_call("GET", "/objects", params=params)
        files = []
        for row in response["items"]:
            if row.get("kind") != "object" or not str(row.get("key", "")).startswith(tuple(PREFIXES.values())):
                continue
            files.append(self.author(self.cloud.summary(row)))
        return {"files": files, "nextCursor": response.get("nextCursor")}

    def search(self, query, kinds):
        prefixes = set(PREFIXES.values()) if "any" in kinds else {prefix for kind, prefix in PREFIXES.items() if kind in kinds}
        if not prefixes:
            return [], [], []
        prefix = next(iter(prefixes)) if len(prefixes) == 1 else None
        try:
            spans, warnings = self.cloud.locate(query, key_prefix=prefix, limit=14)
        except HTTPException as exc:
            if exc.status_code not in {502, 504}:
                raise
            add("atm_search_retries")
            spans, warnings = self.cloud.locate(query, key_prefix=prefix, limit=14)
        matches = [s for s in spans if s["key"].startswith(tuple(prefixes)) and re.fullmatch(VERSION, s["versionId"])]
        candidates = {}
        for span in matches:
            candidates.setdefault((span["key"], span["versionId"]), []).append(span)
        # Round-robin so one email cannot use all the text slots before other hits.
        groups = list(candidates.values())[:6]
        text_spans = [group[i] for i in range(3) for group in groups if i < len(group)]
        if text_spans:
            try:
                rows, notes = self.cloud.read_spans(text_spans[:10])
            except HTTPException as exc:
                warning = exc.detail if isinstance(exc.detail, str) else exc.detail.get("message", "片段读取失败。")
                return [], list(candidates.values()), [*warnings, {"message": warning, "error": "read"}]
            notices = [dict(note, error="read") if "读取失败" in note.get("message", "") else note for note in notes]
            return [self.author(s) for s in rows[:12]], list(candidates.values()), [*warnings, *notices]
        return [], list(candidates.values()), warnings

    def original(self, key, version, byte_range=None, *, timeout=None):
        return self.cloud.original(validate_key(key), validate_version(version), byte_range, timeout=timeout)

    def metadata(self, key, version):
        item = {"key": validate_key(key), "version": validate_version(version), "name": key.rsplit("/", 1)[-1]}
        configured = os.getenv("FOLIO_ATM_BENCH_LOCAL_VIDEO_MANIFEST")
        if configured and key.startswith(PREFIXES["video"]):
            manifest = Path(configured)
            try:
                bucket, _, versions = local_catalog(manifest, manifest.stat().st_mtime_ns)
                row = versions.get(key, {})
                if bucket == self.bucket and row.get("version") == version and row.get("capturedAt"):
                    item["capturedAt"] = row["capturedAt"]
            except (OSError, ValueError, KeyError, TypeError):
                pass  # The optional manifest may be unavailable for cloud-only libraries.
        return item

    def directory(self, item):
        key, version = validate_key(item["key"]), validate_version(item["version"])
        if self.temp is None:
            self.temp = TemporaryDirectory(prefix="atm-bench-", dir=self.staging)
        return Path(self.temp.name) / sha256(f"{key}\0{version}".encode()).hexdigest()

    def local_original(self, item, *, limit=MAX_VISUAL_OBJECT, deadline=None):
        configured = os.getenv("FOLIO_ATM_BENCH_LOCAL_VIDEO_MANIFEST")
        if not configured or not item["key"].startswith(PREFIXES["video"]):
            return None
        partial = None
        try:
            manifest = Path(configured)
            bucket, root, versions = local_catalog(manifest, manifest.stat().st_mtime_ns)
            row = versions.get(item["key"], {})
            if bucket != self.bucket or row.get("version") != item["version"]:
                return None
            size = row["size"]
            source = (root / validate_key(item["key"]).removeprefix(PREFIXES["video"])).resolve(strict=True)
            if not source.is_relative_to(root) or not 0 < size <= limit or source.stat().st_size != size:
                return None
            path = self.directory(item) / "original"
            if path.is_file():
                return path
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            partial = path.with_suffix(".local")
            digest = sha256()
            total = 0
            with measure("atm_local_original"), source.open("rb") as raw, partial.open("wb") as snapshot:
                while block := raw.read(1024 * 1024):
                    total += len(block)
                    if total > size or (deadline is not None and monotonic() >= deadline):
                        return None
                    digest.update(block)
                    snapshot.write(block)
            if total != size or digest.hexdigest() != row["sha256"]:
                add("atm_local_version_mismatches")
                return None
            partial.replace(path)
            add("atm_local_originals")
            add("atm_local_bytes", total)
            return path
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return None
        finally:
            if partial:
                partial.unlink(missing_ok=True)

    def raw_path(self, item):
        path = self.directory(item) / "original"
        if path.exists():
            return path
        remaining = self.deadline - monotonic() if self.deadline is not None else 0
        budget = self.video_byte_limits.get((item["key"], item["version"]), 0)
        if remaining <= 0 or not budget:
            raise HTTPException(504, "已达到本轮视频下载预算。")
        if local := self.local_original(item, limit=budget, deadline=self.deadline):
            return local
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        partial = path.with_suffix(".partial")
        try:
            with self.video_original(item) as response:
                declared = response.headers.get("Content-Length")
                if not declared or int(declared) <= 0:
                    raise HTTPException(502, "原件未提供可核对的长度，无法在下载预算内取帧。")
                length = int(declared)
                if length > budget:
                    raise HTTPException(413, "原件超过本轮剩余视频下载字节预算。")
                total = 0
                with measure("download_body"), partial.open("wb") as handle:
                    for block in response.iter_content(65536):
                        total += len(block)
                        add("cloud_download_bytes", len(block))
                        if total > length:
                            raise HTTPException(413, "原件字节超出下载预算。")
                        if monotonic() >= self.deadline:
                            raise HTTPException(504, "下载超出本轮视频取证时间预算。")
                        handle.write(block)
                if total != length:
                    raise HTTPException(502, "未完整读取 ATM-Bench 原件。")
            partial.replace(path)
            return path
        except (OSError, RequestException, ValueError):
            raise HTTPException(502, "读取 ATM-Bench 原件失败。") from None
        finally:
            partial.unlink(missing_ok=True)

    def video_original(self, item):
        for attempt in range(2):
            remaining = self.deadline - monotonic()
            if remaining <= 0:
                raise HTTPException(504, "已达到本轮视频下载时间预算。")
            timeout = min(12, remaining / 3), min(16, remaining / 2)
            try:
                return self.original(item["key"], item["version"], timeout=timeout)
            except HTTPException as exc:
                if attempt or exc.status_code < 500 or self.deadline - monotonic() < 8:
                    raise
                add("atm_download_header_retries")

    def frame_dir(self, item):
        return self.directory(item) / "frames"

    def previous_frames(self, hints):
        groups = {}
        for hint in hints:
            span = hint["span"]
            key, version = hint["key"], hint["version"]
            time = span.get("start")
            if (hint.get("collectionTarget") == self.bucket and hint.get("status") != "candidate" and key.startswith("video/")
                and re.fullmatch(VERSION, version) and span.get("unit") == "frame"
                and isinstance(time, (int, float)) and math.isfinite(time) and time >= 0):
                groups.setdefault((key, version), []).append(dict(span, key=key, versionId=version))
        return list(groups.values())

    def visual(self, matches, frame_limit, *, previous=False):
        # Cloud order is relevance order. Reserve the complete frame allocation before
        # opening originals, including slots that might fail to download or decode.
        candidates = [spans for spans in matches if spans[0]["key"].startswith(PREFIXES["video"])]
        planned = candidates[:min(VIDEO_REVIEW_LIMIT, frame_limit)]
        if not planned:
            return [], []
        frames_each, extra = divmod(frame_limit, len(planned))
        byte_limit = min(MAX_VISUAL_OBJECT, MAX_VIDEO_DOWNLOAD // len(planned))
        self.video_byte_limits = {(s[0]["key"], s[0]["versionId"]): byte_limit for s in planned}
        if self.temp is None:
            self.temp = TemporaryDirectory(prefix="atm-bench-", dir=self.staging)
        self.deadline = monotonic() + VIDEO_REVIEW_SECONDS
        entries, warnings = [], []
        with ThreadPoolExecutor(max_workers=len(planned)) as executor:
            pending = [executor.submit(copy_context().run, self.review_video, spans, frames_each + (index < extra), previous)
                       for index, spans in enumerate(planned)]
            for job in pending:
                frames, warning = job.result()
                entries.extend((self.author(source), pixels) for source, pixels in frames)
                if warning:
                    warnings.append(warning)
        return entries, warnings

    def review_video(self, spans, count, previous):
        span = spans[0]
        item = self.metadata(span["key"], span["versionId"])
        name = item["name"]
        if not (preview_type(name) or "").startswith("video/"):
            return [], f"{name} · 视频格式暂不支持取帧。"
        prior = list({s["start"]: s for s in spans}.values())[:count] if previous else []
        if prior and self.owner:
            cached = []
            now = monotonic()
            with frame_cache_lock:
                for s in prior:
                    key = self.frame_key(s)
                    value = frame_cache.get(key)
                    if value and value[0] > now:
                        cached.append(value[1])
                        frame_cache.move_to_end(key)
            if len(cached) == len(prior):
                add("atm_frame_cache_hits", len(cached))
                return cached, None
        times = [s["start"] for s in prior]
        add("atm_video_decode_attempts")
        try:
            frames = visual_sources(self, item, spans, limit=count, hints=times, deadline=self.deadline)
        except HTTPException as exc:
            reason = exc.detail if isinstance(exc.detail, str) else "Graphon 原件读取失败。"
            return [], f"{name} · {reason}"
        if frames and self.owner:
            with frame_cache_lock:
                for source, pixels in frames:
                    key = self.frame_key(source["span"])
                    frame_cache[key] = (monotonic() + FRAME_CACHE_SECONDS, (source, pixels))
                    frame_cache.move_to_end(key)
                while len(frame_cache) > FRAME_CACHE_LIMIT:
                    frame_cache.popitem(last=False)
        return frames, None if frames else f"{name} · 在取帧预算内没有读到可用画面。"

    def frame_key(self, span):
        return self.owner, self.bucket, span["key"], span["versionId"], span["start"], span.get("quality")

