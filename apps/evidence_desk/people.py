"""Recognize enrolled identities in one immutable, short MP4, on the Folio host."""

import base64
import math
import os
from pathlib import Path
from tempfile import TemporaryFile
from threading import Lock

from fastapi import HTTPException

from .service import MAX_BYTES, check_key

busy = Lock()
STEP = 0.5


def overlap(a, b):
    x = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    y = max(0, min(a[3], b[3]) - max(a[1], b[1]))

    def area(r):
        return (r[2] - r[0]) * (r[3] - r[1])

    return x * y / max(1, area(a) + area(b) - x * y)


def scan(file, root, minimum, margin):
    import av
    import cv2
    import numpy as np

    detector = cv2.FaceDetectorYN.create(str(root / "yunet.onnx"), "", (320, 320), 0.85)
    model = cv2.FaceRecognizerSF.create(str(root / "sface.onnx"), "")

    def faces(image):
        h, w = image.shape[:2]
        scale = min(1, 960 / max(w, h))
        image = cv2.resize(image, (max(1, round(w * scale)), max(1, round(h * scale))))
        h, w = image.shape[:2]
        detector.setInputSize((w, h))
        _, rows = detector.detect(image)
        found = []
        for row in [] if rows is None else rows:
            x, y, width, height = row[:4]
            box = (
                max(0, int(x)),
                max(0, int(y)),
                min(w, math.ceil(x + width)),
                min(h, math.ceil(y + height)),
            )
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            vec = model.feature(model.alignCrop(image, row)).flatten()
            found.append((box, vec / max(float(np.linalg.norm(vec)), 1e-9)))
        return image, found

    gallery = {}
    for person in sorted((root / "refs").iterdir()):
        if not person.is_dir():
            continue
        samples = []
        for photo in sorted(person.iterdir()):
            if photo.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
                continue
            img = cv2.imread(str(photo))
            detected = faces(img)[1] if img is not None else []
            if len(detected) != 1:
                raise HTTPException(
                    422, f"参考照片须恰有一张清晰人脸：{person.name}/{photo.name}"
                )
            samples.append(detected[0][1])
        if len(samples) < 2 or person.name == "未知":
            raise HTTPException(422, "每个有效标签至少需要两张参考照片，未知为保留标签")
        gallery[person.name] = np.stack(samples)
    if not gallery:
        raise HTTPException(422, "参考库为空")

    def identify(vector):
        scores = sorted(
            ((float(np.max(refs @ vector)), label) for label, refs in gallery.items()),
            reverse=True,
        )
        score, label = scores[0]
        if score < minimum or (len(scores) > 1 and score - scores[1][0] < margin):
            label = "未知"
        return label, score

    def still(image, box):
        small = image.copy()
        cv2.rectangle(small, box[:2], box[2:], (0, 240, 255), 3)
        h, w = small.shape[:2]
        small = cv2.resize(
            small,
            (max(1, round(w * 320 / max(w, h))), max(1, round(h * 320 / max(w, h)))),
        )
        ok, data = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 70])
        if not ok:
            raise HTTPException(422, "无法生成证据帧")
        return base64.b64encode(data).decode("ascii")

    events, previous = [], []
    first = None
    last_sample = -STEP
    last_time = -1.0
    duration = 0.0
    with av.open(file, format="mov", options={"enable_drefs": "0"}) as container:
        if len(container.streams.video) != 1:
            raise HTTPException(415, "需要单视频轨 MP4")
        stream = container.streams.video[0]
        if (
            stream.codec_context.name != "h264"
            or stream.width * stream.height > 3840 * 2160
        ):
            raise HTTPException(415, "验收支持不超过 4K 的 H.264 MP4")
        for frame in container.decode(stream):
            if frame.time is None:
                raise HTTPException(422, "视频缺少显示时间戳")
            if first is None:
                first = frame.time
            t = round(frame.time - first, 6)
            if t < last_time or t > 120 or frame.width * frame.height > 3840 * 2160:
                raise HTTPException(422, "视频超过限制或显示时间戳倒退")
            last_time = t
            duration = float((frame.duration or 0) * frame.time_base)
            if t - last_sample < STEP - 0.000001:
                continue
            if t - last_sample > STEP * 1.6:
                previous = []
            last_sample = t
            pixels = frame.to_ndarray(format="bgr24")
            if frame.rotation % 90:
                raise HTTPException(422, "需要直角旋转的视频")
            pixels = np.ascontiguousarray(np.rot90(pixels, (frame.rotation // 90) % 4))
            image, detections = faces(pixels)
            observations = [(box, *identify(v)) for box, v in detections]
            labels = [label for _, label, _ in observations]
            active = []
            for box, label, score in observations:
                if labels.count(label) > 1:
                    label = "未知"
                same = [e for e in previous if e["label"] == label]
                best = max(same, key=lambda e: overlap(box, e["box"]), default=None)
                if best is None or (
                    label == "未知" and overlap(box, best["box"]) < 0.25
                ):
                    if len(events) >= 160:
                        raise HTTPException(422, "候选片段超过 160，请使用较短视频")
                    best = {
                        "label": label,
                        "start": t,
                        "at": t,
                        "samples": 0,
                        "score": round(score, 3),
                        "jpeg": still(image, box),
                    }
                    events.append(best)
                else:
                    previous.remove(best)
                best.update(end=t + STEP, samples=best["samples"] + 1, box=box)
                active.append(best)
            previous = active
        if duration <= 0 and stream.duration and first is not None:
            start = float((stream.start_time or 0) * stream.time_base)
            duration = (
                start + float(stream.duration * stream.time_base) - first - last_time
            )
    if first is None or duration <= 0:
        raise HTTPException(422, "无法确定最后一帧结束时间")
    end = last_time + duration
    if end > 120.001:
        raise HTTPException(422, "视频超过 120 秒")
    for e in events:
        e.pop("box")
        e["end"] = round(min(e["end"], end), 3)
        if e["samples"] < 2:
            e["label"] = "未知"
    return events


def recognize(lib, key, version):
    key = check_key(key)
    item = lib.metadata(key)
    if item["version"] != version:
        raise HTTPException(409, "文件版本已变更，请刷新")
    if not key.lower().endswith(".mp4") or not 0 < item["size"] <= MAX_BYTES:
        raise HTTPException(415, "请选择不超过 100 MiB 的 MP4")
    root = os.getenv("FOLIO_FACE_HOME")
    if not root:
        raise HTTPException(503, "主机尚未配置人物参考库")
    if not busy.acquire(blocking=False):
        raise HTTPException(409, "已有视频正在分析")
    try:
        import av
        import cv2

        minimum = float(os.getenv("FOLIO_FACE_MIN", "0.50"))
        margin = float(os.getenv("FOLIO_FACE_MARGIN", "0.08"))
        if not (0 < minimum <= 1 and 0 <= margin <= 1):
            raise HTTPException(503, "识别阈值配置无效")
        with TemporaryFile() as file, lib.original(key, version) as response:
            for chunk in response.iter_content(65536):
                if file.tell() + len(chunk) > item["size"]:
                    raise HTTPException(502, "原件长度异常")
                file.write(chunk)
            if file.tell() != item["size"]:
                raise HTTPException(502, "原件不完整")
            file.seek(0)
            events = scan(file, Path(root), minimum, margin)
        return {
            "key": key,
            "version": version,
            "step": STEP,
            "minimum": minimum,
            "margin": margin,
            "events": events,
        }
    except ImportError as exc:
        raise HTTPException(503, "缺少本地视频依赖") from exc
    except (OSError, ValueError, av.FFmpegError, cv2.error) as exc:
        raise HTTPException(422, "请检查模型文件、参考库、阈值及视频编码") from exc
    finally:
        busy.release()
