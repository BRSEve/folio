"""Shared evidence library with browser-local conversations."""

from contextlib import asynccontextmanager
from urllib.parse import quote
import re
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .access import LAN, check_access
from .library_qa import READABLE_SHEETS, ask_library
from . import sheets
from pathlib import Path
from .people import recognize
from .media import preview_type, visual_sources
from .service import (
    HERE,
    MAX_BYTES,
    MODEL_LABEL,
    TEXT_SUFFIXES,
    Library,
    answer,
    check_key,
)


@asynccontextmanager
async def lifespan(app):
    app.state.library = Library()
    yield


app = FastAPI(
    title="证据工作台",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=[LAN] if LAN else ["127.0.0.1", "localhost", "[::1]"],
)


@app.middleware("http")
async def local_requests(request: Request, call_next):
    denied = check_access(request)
    if denied is not None:
        return denied
    if (
        request.method == "POST"
        and request.headers.get("content-type", "").split(";")[0] != "application/json"
    ):
        return JSONResponse({"detail": "需要 JSON 请求。"}, status_code=415)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self'; "
        "connect-src 'self' https://*.storage.graphon.sh https://storage.graphon.sh; "
        "media-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    return response


class Upload(BaseModel):
    name: str = Field(min_length=1, max_length=180)
    size: int = Field(gt=0, le=MAX_BYTES)
    mime: str = Field(default="application/octet-stream", min_length=1, max_length=150)


class FileVersion(BaseModel):
    key: str = Field(min_length=1, max_length=260)
    version: str = Field(min_length=1, max_length=160)


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class Question(BaseModel):
    history: list[HistoryMessage] = Field(default_factory=list)
    version: str | None = Field(default=None, max_length=160, pattern=r"^[\w.-]+$")
    question: str = Field(min_length=1, max_length=4000)
    key: str | None = Field(default=None, max_length=260)


@app.get("/api/files")
def files(request: Request, cursor: str | None = Query(None, max_length=4000)):
    return request.app.state.library.files(cursor)


@app.post("/api/uploads")
def upload(body: Upload, request: Request):
    return request.app.state.library.upload(body.name, body.size, body.mime)


@app.get("/api/file")
def file(request: Request, key: str = Query(max_length=260)):
    return request.app.state.library.metadata(key)


@app.post("/api/files/remove")
def remove(body: FileVersion, request: Request):
    return request.app.state.library.remove(body.key, body.version)


@app.post("/api/people")
def people(body: FileVersion, request: Request):
    return recognize(request.app.state.library, body.key, body.version)


@app.get("/api/source")
def source(
    request: Request,
    key: str = Query(max_length=260),
    version: str = Query(min_length=1, max_length=160, pattern=r"^[\w.-]+$"),
):
    check_key(key)
    view = request.query_params.get("view")
    mime = preview_type(key) if view == "media" else None
    if view == "text" and key.lower().endswith(".txt"):
        mime = "text/plain"
    byte_range = (
        request.headers.get("range")
        if mime and mime.startswith(("video/", "audio/"))
        else None
    )
    if byte_range and not re.fullmatch(
        r"bytes=(?:\d{1,18}-\d{0,18}|-\d{1,18})", byte_range
    ):
        raise HTTPException(416, "无效的播放范围。")
    upstream = request.app.state.library.original(key, version, byte_range)

    def chunks():
        with upstream:
            yield from upstream.iter_content(65536)

    headers = {
        "Content-Disposition": ("inline" if mime else "attachment")
        + "; filename*=UTF-8''"
        + quote(key.rsplit("/", 1)[-1], safe="")
    }
    for header in ("Content-Range", "Content-Length", "Accept-Ranges"):
        if header in upstream.headers:
            headers[header] = upstream.headers[header]
    return StreamingResponse(
        chunks(),
        status_code=upstream.status_code,
        headers=headers,
        media_type=mime or "application/octet-stream",
    )


@app.post("/api/ask")
def ask(body: Question, request: Request):
    question = body.question.strip()
    if not question:
        raise HTTPException(400, "请输入问题。")
    lib = request.app.state.library
    if len(body.history) > 16:
        raise HTTPException(422, "最多接收最近 16 条历史消息。")
    history = [{"role": m.role, "content": m.content} for m in body.history]
    # The latest user turn supplies referents for short follow-up search queries.
    previous = next((m.content for m in reversed(body.history) if m.role == "user"), "")
    query = previous[-800:] + "\n" + question if previous else question
    images = []
    if body.key is None:
        return ask_library(lib, question, history)
    key = check_key(body.key)
    item = lib.metadata(key)
    if body.version and body.version != item["version"]:
        raise HTTPException(
            409, "所选版本已变更，请重新选择文件。旧回答仍可查看原引用。"
        )
    if (preview_type(key) or "").startswith(("image/", "video/")):
        matched_spans = []
        try:
            sources, warnings = lib.search(query, key, item["version"], matched_spans)
        except HTTPException as exc:
            if exc.status_code not in {429, 502} and not (
                isinstance(exc.detail, dict)
                and exc.detail.get("code") == "plan_limit_reached"
            ):
                raise
            sources = []
            warnings = [{"message": "Graphon 索引检索暂不可用，本次读取所选版本原件。"}]
        for source, image in visual_sources(lib, item, matched_spans):
            sources.append(source)
            images.append((len(sources), image))
        mode = "media"
    elif Path(key).suffix.lower() in READABLE_SHEETS:
        sources, warnings, mode = sheets.rows(lib, item, query), [], "file"
    elif item["size"] <= 96000 and (
        item["type"].startswith("text/") or Path(key).suffix.lower() in TEXT_SUFFIXES
    ):
        sources, warnings = lib.selected_text(key, item), []
        mode = "file"
    else:
        sources, warnings = lib.search(query, key, item["version"])
        mode = "file"
    warnings.append(
        {"message": "当前只核对所选文件。如需从其他文件取证，请切换到全库问答。"}
    )
    message, cited = answer(
        question,
        sources,
        history,
        images,
        scope=item["key"].split("/")[-1],
        gaps=[w.get("message", "") for w in warnings],
    )
    return {
        "answer": message,
        "model": MODEL_LABEL if sources else None,
        "mode": mode,
        "cited": cited,
        "evidence": sources,
        "warnings": warnings,
    }


app.mount("/", StaticFiles(directory=HERE / "static", html=True), name="desk")
