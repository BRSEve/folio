"""Stage original album files through the same version and indexing queue as uploads."""

from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException

from .service import MAX_BYTES, clean_name


def load_album(manifest):
    records = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(records, list):
        raise ValueError("相册清单须为 JSON 数组。")
    for row in records:
        path = Path(row["path"])
        if path.is_absolute() or not path.parts or ".." in path.parts:
            raise ValueError("清单路径须指向原件目录中的相对位置。")
        if clean_name(row["name"]) != row["name"]:
            raise ValueError("相册原文件名无效。")
        if not re.fullmatch(r"[0-9a-f]{64}", row["sha256"]):
            raise ValueError("相册清单缺少有效的 SHA-256。")
        if type(row["size"]) is not int or row["size"] < 0:
            raise ValueError("相册清单中的长度无效。")
        if not re.fullmatch(r"[a-zA-Z0-9.+_-]{1,70}/[a-zA-Z0-9.+_-]{1,80}", row["mime"]):
            raise ValueError("相册清单中的媒体类型无效。")
        if row.get("capturedAt") is not None:
            datetime.fromisoformat(row["capturedAt"])
    return records


def stage_original(state, owner, root, row):
    path = (root / row["path"]).resolve(strict=True)
    size = row["size"]
    if not path.is_relative_to(root) or (root / row["path"]).is_symlink() or not path.is_file():
        raise ValueError("原件必须是指定目录中的普通文件。")
    if not 0 < size <= MAX_BYTES:
        raise ValueError("原件长度超出 Folio 上传限制。")
    digest, total = sha256(), 0
    with state.temporary() as handle:
        staged = Path(handle.name)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as raw:
                while chunk := raw.read(1024 * 1024):
                    total += len(chunk)
                    if total > size:
                        raise ValueError("原件长度与清单不符。")
                    digest.update(chunk)
                    handle.write(chunk)
            if total != size or digest.hexdigest() != row["sha256"]:
                raise ValueError("原件长度或 SHA-256 与清单不符。")
            handle.close()
            stamp = uuid5(NAMESPACE_URL, "folio-album:" + row["sha256"]).hex
            return state.save_upload(
                owner, stamp, row["name"], row["mime"], size, row["sha256"], staged,
                album=True, captured_at=row.get("capturedAt"),
            )
        finally:
            staged.unlink(missing_ok=True)


def import_album(state, username, root, records, report):
    root = root.resolve(strict=True)
    user = state.user(username)
    if not user or user["bucket"] == os.getenv("FOLIO_ATM_BENCH_BUCKET_ID", "").strip():
        raise ValueError("目标账户需要独立的个人文件桶。")
    counts = defaultdict(Counter)
    with open(report, "x", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as receipt:
        for row in records:
            media = row["mime"].partition("/")[0]
            result = dict(name=row["name"], mime=row["mime"], sha256=row["sha256"])
            try:
                saved = stage_original(state, user["id"], root, row)
            except (ValueError, OSError, HTTPException) as exc:
                reason = exc.detail if isinstance(exc, HTTPException) else str(exc)
                result.update(status="failed", reason=reason)
            else:
                result.update(
                    status="duplicate" if saved.get("reused") else "imported",
                    key=saved["key"], version=saved["version"], capturedAt=saved["capturedAt"],
                )
            receipt.write(json.dumps(result, ensure_ascii=False) + "\n")
            receipt.flush()
            counts[media][result["status"]] += 1
    return counts
