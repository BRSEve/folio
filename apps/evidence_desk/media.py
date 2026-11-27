"""Prepare version-bound visual evidence for a selected image or video."""

import base64
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryFile
from threading import BoundedSemaphore

import av
from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError

from .service import MAX_BYTES, evidence

MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
}
DEMUX = {".mp4": "mov", ".mov": "mov", ".webm": "matroska"}
MAX_FRAMES = 20
slots = BoundedSemaphore(2)


def preview_type(key):
    return MIME.get(Path(key).suffix.lower())


def encode(image):
    image.thumbnail((1440, 1440))
    out = BytesIO()
    image.convert("RGB").save(out, format="JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def visual_sources(lib, item, matched_spans):
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "其他视频正在读取，请稍后再试。")
    try:
        with TemporaryFile() as raw, lib.original(
            item["key"], item["version"]
        ) as response:
            for block in response.iter_content(65536):
                raw.write(block)
                if raw.tell() > MAX_BYTES:
                    raise HTTPException(413, "媒体超过 100 MiB。")
            if raw.tell() != item["size"]:
                raise HTTPException(502, "未能完整读取此版本原件。")
            raw.seek(0)
            base = {"key": item["key"], "versionId": item["version"]}
            if preview_type(item["key"]).startswith("image/"):
                with Image.open(raw, formats=["JPEG", "PNG", "WEBP"]) as image:
                    if image.width * image.height > 40_000_000:
                        raise HTTPException(413, "图片超过 4000 万像素。")
                    return [
                        (
                            evidence(dict(base, unit="image"), "此版本原图的画面。"),
                            encode(ImageOps.exif_transpose(image)),
                        )
                    ]
            return video_sources(raw, base, matched_spans)
    except (
        av.FFmpegError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        ValueError,
        OverflowError,
    ) as exc:
        raise HTTPException(422, "无法解码这份媒体，请检查文件格式。") from exc
    finally:
        slots.release()


def video_sources(raw, base, matched_spans):
    with av.open(
        raw,
        format=DEMUX[Path(base["key"]).suffix.lower()],
        options={"enable_drefs": "0"},
    ) as container:
        if not container.streams.video:
            raise HTTPException(422, "此文件没有视频轨。")
        stream = container.streams.video[0]
        if stream.width * stream.height > 3840 * 2160:
            raise HTTPException(413, "视频分辨率超过 4K。")
        origin = stream.start_time or 0
        duration = (
            float(stream.duration * stream.time_base)
            if stream.duration
            else (container.duration or 0) / av.time_base
        )
        if not 0 < duration <= 3600:
            raise HTTPException(422, "需要时长已知且不超过一小时的视频。")
        # Sample the timeline as well as the start of ranked Graphon time spans.
        ranked = [s["start"] for s in matched_spans if s.get("unit") == "seconds"]
        targeted = sorted({float(t) for t in ranked if 0 <= t < duration})[:4]
        last = max(0, duration - 0.5)
        step = max(0.5, last / (MAX_FRAMES - 1))
        times = [i * step for i in range(MAX_FRAMES) if i * step < duration]
        # Replace the nearest grid sample with each ranked start, within the same budget.
        for t in targeted:
            nearest = min(range(len(times)), key=lambda i: abs(times[i] - t))
            times[nearest] = t
        results = []
        seen = set()
        for target in sorted(set(times)):
            stamp = origin + int(target / float(stream.time_base))
            container.seek(stamp, stream=stream, backward=True)
            for frame in container.decode(stream):
                if frame.pts is None or frame.pts < stamp:
                    continue
                t = round(float((frame.pts - origin) * stream.time_base), 3)
                if t not in seen:
                    seen.add(t)
                    source = evidence(
                        dict(base, unit="frame", start=t),
                        f"视频采样帧，播放时间 {t:g} 秒。",
                    )
                    if frame.width * frame.height > 3840 * 2160:
                        raise HTTPException(413, "视频帧超过 4K。")
                    image = frame.to_image()
                    if frame.rotation:
                        image = image.rotate(frame.rotation, expand=True)
                    results.append((source, encode(image)))
                break
        return results
