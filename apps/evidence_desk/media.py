"""Bounded, version-local image and video evidence."""

import base64
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import BoundedSemaphore
from time import monotonic
import math
import os

import av
from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError

from .metrics import add, measure
from .service import evidence

MIME = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
    ".flac": "audio/flac", ".aac": "audio/aac",
}
DEMUX = {".mp4": "mov", ".mov": "mov", ".webm": "matroska"}


@dataclass(frozen=True)
class Quality:
    edge: int
    jpeg: int
    max_bytes: int


QUALITY = {
    "timeline": Quality(480, 74, 80 * 1024),
    "normal": Quality(768, 82, 180 * 1024),
    "detail": Quality(1440, 88, 400 * 1024),
}
slots = BoundedSemaphore(2)


def preview_type(name):
    return MIME.get(Path(name).suffix.lower())


def encode(image, grade):
    quality = QUALITY[grade]
    add("encode_calls")
    with measure("encode"):
        image.thumbnail((quality.edge, quality.edge))
        out = BytesIO()
        image.convert("RGB").save(out, format="JPEG", quality=quality.jpeg)
        return out.getvalue() if out.tell() <= quality.max_bytes else None


def data_url(jpeg):
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")


@contextmanager
def visual_slot():
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "其他媒体正在解码，请稍后重试。")
    try:
        yield
    except (av.FFmpegError, UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, OverflowError):
        raise HTTPException(422, "无法读取该版本的画面。") from None
    finally:
        slots.release()


def write_cached(path, contents):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix="temp-", delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(contents)
            handle.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def frame_path(lib, item, at, grade):
    return lib.frame_dir(item) / f"{grade}-{at:.6f}.jpg"


def cached_frames(lib, item):
    result = []
    for path in lib.frame_dir(item).glob("*.jpg"):
        grade, _, stamp = path.stem.partition("-")
        if grade in QUALITY and stamp and stamp.replace(".", "", 1).isdigit():
            result.append((float(stamp), grade, path))
    return sorted(result)


def frame_entry(item, at, grade, jpg):
    span = dict(key=item["key"], versionId=item["version"], unit="frame", start=at, quality=grade)
    return evidence(span, f"视频采样帧，播放时间 {at:g} 秒。", item["name"]), data_url(jpg)


def from_cache(item, frames):
    result = []
    for at, grade, path in frames:
        try:
            jpeg = path.read_bytes()
        except OSError:
            continue
        if len(jpeg) <= QUALITY[grade].max_bytes:
            add("frame_cache_hits")
            result.append(frame_entry(item, at, grade, jpeg))
    return result


@contextmanager
def movie(lib, item):
    suffix = Path(item["name"]).suffix.lower()
    if suffix not in DEMUX:
        raise HTTPException(415, "此视频编码容器暂无视觉支持。")
    with measure("decode"):
        container = av.open(str(lib.raw_path(item)), format=DEMUX[suffix], options={"enable_drefs": "0"})
    with container:
        if not container.streams.video:
            raise HTTPException(422, "此文件没有视频轨。")
        stream = container.streams.video[0]
        if stream.width * stream.height > 3840 * 2160:
            raise HTTPException(413, "视频分辨率超过 4K。")
        duration = float(stream.duration * stream.time_base) if stream.duration else (container.duration or 0) / av.time_base
        if not 0 < duration <= 3600:
            raise HTTPException(422, "需要时长已知且不超过一小时的视频。")
        yield container, stream, duration


def grid(lo, hi, n):
    if n < 2:
        return [(lo + hi) / 2]
    return [lo + (hi - lo) * i / (n - 1) for i in range(n)]


def targets(spans, duration, limit):
    last = max(0, duration - min(0.08, duration / 4))
    ranges = []
    for span in spans:
        if span.get("unit") == "seconds" and all(isinstance(span.get(x), (int, float)) and math.isfinite(span[x]) for x in ("start", "end")):
            lo, hi = max(0, span["start"] - 1.05), min(last, span["end"] + 0.35)
            if lo <= hi:
                ranges.append((lo, hi))
        if len(ranges) == 3:
            break
    merged = []
    for lo, hi in sorted(ranges):
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    if not merged:
        return grid(0, last, limit)
    points = []
    for index, (lo, hi) in enumerate(merged[:limit]):
        count = limit // len(merged) + (index < limit % len(merged))
        points.extend(grid(lo, hi, count))
    return points


def decode(lib, item, opened, times, grade, *, limit_decoded, seconds):
    container, stream, duration = opened
    origin = stream.start_time or 0
    time_base = float(stream.time_base)
    groups = []
    for target in sorted(set(t for t in times if 0 <= t < duration)):
        if groups and target - groups[-1][-1] <= 1.25:
            groups[-1].append(target)
        else:
            groups.append([target])
    frames = []
    seen = set()
    deadline = monotonic() + seconds
    for group in groups:
        if monotonic() >= deadline:
            add("decode_budget_stops")
            break
        stamps = [origin + round(t / time_base) for t in group]
        with measure("decode"):
            container.seek(stamps[0], stream=stream, backward=True)
        add("decode_seeks")
        iterator = iter(container.decode(stream))
        index = 0
        while index < len(stamps) and limit_decoded and monotonic() <= deadline:
            try:
                with measure("decode"):
                    frame = next(iterator)
            except StopIteration:
                break
            add("decoded_frames")
            limit_decoded -= 1
            if frame.pts is None or frame.pts < stamps[index]:
                continue
            while index < len(stamps) and stamps[index] <= frame.pts:
                index += 1
            at = round((frame.pts - origin) * time_base, 6)
            if at in seen or at < 0:
                continue
            seen.add(at)
            if frame.width * frame.height > 3840 * 2160:
                raise HTTPException(413, "视频帧超过 4K。")
            edge = QUALITY[grade].edge
            scale = min(1, edge / max(frame.width, frame.height))
            with measure("encode"):
                image = frame.reformat(width=max(1, round(frame.width * scale)), height=max(1, round(frame.height * scale)), format="rgb24").to_image()
                if frame.rotation:
                    image = image.rotate(frame.rotation, expand=True)
            if jpg := encode(image, grade):
                path = frame_path(lib, item, at, grade)
                write_cached(path, jpg)
                frames.append((at, grade, path))
        if not limit_decoded or monotonic() > deadline:
            add("decode_budget_stops")
            break
    return frames


def build_timeline(lib, item):
    with visual_slot(), movie(lib, item) as opened:
        duration = opened[2]
        last = max(0, duration - min(0.08, duration / 4))
        points = grid(0, last, min(24, max(2, int(duration * 2) + 1)))
        frames = decode(lib, item, opened, points, "timeline", limit_decoded=2400, seconds=12)
        if frames:
            write_cached(lib.frame_dir(item) / "duration", str(duration).encode("ascii"))


def select_cache(frames, times):
    selected = []
    for at in times:
        best = min(frames, key=lambda f: (abs(f[0] - at), -QUALITY[f[1]].edge))
        if best not in selected and all(best[0] != f[0] for f in selected):
            selected.append(best)
    return selected


def visual_sources(lib, item, spans=(), *, limit, hints=(), deadline=None):
    mime = preview_type(item["name"]) or ""
    if limit <= 0 or not mime.startswith(("image/", "video/")):
        return []
    original = lib.raw_path(item)
    if mime.startswith("image/"):
        path = lib.frame_dir(item) / "original-detail.jpg"
        if path.exists():
            jpeg = path.read_bytes()
            add("frame_cache_hits")
        else:
            with visual_slot(), Image.open(original, formats=["JPEG", "PNG", "WEBP"]) as image:
                if image.width * image.height > 40_000_000:
                    raise HTTPException(413, "图片超过 4000 万像素。")
                oriented = ImageOps.exif_transpose(image)
                jpeg = encode(oriented, "detail") or encode(oriented, "normal")
                if not jpeg:
                    raise HTTPException(413, "这张照片缩小后仍超过画面大小限制。")
                write_cached(path, jpeg)
        span = dict(key=item["key"], versionId=item["version"], unit="image")
        return [(evidence(span, "此版本原图的画面。", item["name"]), data_url(jpeg))] if jpeg else []

    # Resolve the version before touching its cache, even on a follow-up.
    cached = cached_frames(lib, item)
    if hints and cached:
        frames = select_cache(cached, hints[:limit])
        exact = [frame for frame in frames if any(abs(frame[0] - hint) < 0.002 for hint in hints)]
        if exact:
            return from_cache(item, exact)
    duration_path = lib.frame_dir(item) / "duration"
    if not hints and cached and duration_path.exists():
        duration = float(duration_path.read_text())
        return from_cache(item, select_cache(cached, targets(spans, duration, limit)))
    with visual_slot(), movie(lib, item) as opened:
        points = list(hints[:limit]) or targets(spans, opened[2], limit)
        seconds = 3 if deadline is None else min(3, deadline - monotonic())
        if seconds <= 0:
            raise HTTPException(504, "视觉取证达到本轮时间预算。")
        return from_cache(item, decode(lib, item, opened, points, "normal", limit_decoded=480, seconds=seconds))
