"""Folio API with authenticated private originals, evidence and chats."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import quote
from uuid import uuid4
import fcntl
import hashlib
import json
import os
import re
import time
from threading import Lock

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, validator
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .access import LAN, TLS_NAME, check_access
from .atm_bench import AtmBench, target_for
from .conversations import Conversations
from .jobs import Workers
from .library import UserLibrary
from .chat import ask_library
from .library_qa import detail
from .media import frame_path, preview_type
from .metrics import trace
from .people import recognize
from .service import HERE, MAX_BYTES, atm_model_allowed, clean_name, load_settings
from .state import IDENTIFIER, SESSION_SECONDS, State

COOKIE = "__Host-folio_session"
RELEASE_SHA = os.getenv("FOLIO_RELEASE_SHA", "")


@asynccontextmanager
async def lifespan(app):
    load_settings(require_bucket=False)
    state = app.state.storage = State()
    with (state.root / "service.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("该 Folio 数据目录已有运行中的服务。") from None
        app.state.chats = Conversations(state)
        app.state.chats.recover()
        with state.connect(write=True) as db:
            db.execute("UPDATE jobs SET lease = NULL, lease_until = 0")
        workers = Workers(state)
        workers.start()
        try:
            yield
        finally:
            workers.close()


app = FastAPI(title="Folio 证据工作台", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=list({LAN, TLS_NAME} - {""}) if LAN else ["127.0.0.1", "localhost", "[::1]"],
)


@app.middleware("http")
async def local_requests(request: Request, call_next):
    if (denied := check_access(request)) is not None:
        return denied
    if request.method == "POST" and request.headers.get("content-type", "").split(";")[0] != "application/json":
        return JSONResponse({"detail": "需要 JSON 请求。"}, status_code=415)
    if request.url.path == "/api/ask":
        trace_id = uuid4().hex
        with trace(trace_id) as row:
            response = await call_next(request)
            if row is not None:
                row["status"] = response.status_code
                response.headers["X-Folio-Trace"] = trace_id
    else:
        response = await call_next(request)
    if RELEASE_SHA:
        response.headers["X-Folio-Commit"] = RELEASE_SHA
    response.headers.update({
        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "private, no-store",
        "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self'; connect-src 'self'; media-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
    })
    return response


def account(request):
    return request.app.state.storage.authenticate(request.cookies.get(COOKIE))


def library(request):
    return UserLibrary(request.app.state.storage, account(request))


def shared_library(request):
    if not (bucket := target_for(account(request))):
        raise HTTPException(404, "ATM-Bench 当前不可访问。")
    return AtmBench(bucket, request.app.state.storage.staging)


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class FileVersion(BaseModel):
    key: str = Field(min_length=32, max_length=32)
    version: str = Field(min_length=32, max_length=32)

    @validator("key", "version")
    def valid_file_id(cls, value):
        if not re.fullmatch(IDENTIFIER, value):
            raise ValueError("无效的文件或版本标识。")
        return value


class ChatChange(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=100)
    draft: str | None = Field(default=None, max_length=4000)
    file: FileVersion | None = None
    scope: Literal["all", "personal", "atm-bench"] | None = None


class Question(BaseModel):
    class Config:
        extra = "forbid"

    chat: str = Field(min_length=32, max_length=32)
    id: str = Field(min_length=32, max_length=32)
    question: str = Field(min_length=1, max_length=4000)

    @validator("chat", "id")
    def valid_chat_id(cls, value):
        if not re.fullmatch(IDENTIFIER, value):
            raise ValueError("无效的聊天标识。")
        return value


login_lock = Lock()
login_attempts = {}


@app.post("/api/login")
def login(body: Credentials, request: Request):
    if request.url.scheme != "https":
        raise HTTPException(403, "请通过 HTTPS 登录。")
    peer = request.client.host
    now = time.monotonic()
    with login_lock:
        expired = [address for address, (at, _) in login_attempts.items() if now - at >= 60]
        for address in expired:
            del login_attempts[address]
        started, attempts = login_attempts.get(peer, (now, 0))
        if attempts >= 12:
            raise HTTPException(429, "登录请求过多，请稍后再试。")
        login_attempts[peer] = (started, attempts + 1)
    storage = request.app.state.storage
    token = storage.login(body.username.strip(), body.password)
    storage.logout(request.cookies.get(COOKIE))
    with login_lock:
        login_attempts.pop(peer, None)
    response = JSONResponse({"signedIn": True})
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, secure=True, httponly=True, samesite="strict", path="/")
    return response


@app.post("/api/logout")
def logout(request: Request):
    request.app.state.storage.logout(request.cookies.get(COOKIE))
    response = JSONResponse({"signedIn": False})
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


@app.get("/api/account")
def who(request: Request):
    user = account(request)
    available = bool(target_for(user))
    return {"id": user["id"], "username": user["username"], "atmBench": available, "atmBenchModel": available and atm_model_allowed()}


@app.get("/api/files")
def files(request: Request, cursor: int = Query(0, ge=0)):
    lib = library(request)
    rows = lib.state.versions(lib.owner, limit=101, offset=cursor)
    return {"files": [lib.state.public(row) for row in rows[:100]], "nextCursor": str(cursor + 100) if len(rows) > 100 else None}


@app.get("/api/file")
def file(request: Request, key: str = Query(pattern=IDENTIFIER), version: str | None = Query(default=None, pattern=IDENTIFIER)):
    lib = library(request)
    return lib.state.public(lib.state.version(lib.owner, key, version))


@app.get("/api/atm-bench/files")
def benchmark_files(
    request: Request,
    kind: Literal["all", "document", "image", "video"] = "all",
    cursor: str | None = Query(None, max_length=4000),
):
    return shared_library(request).files(kind, cursor)


@app.get("/api/atm-bench/source")
def benchmark_source(
    request: Request, key: str = Query(min_length=1, max_length=1024),
    version: str = Query(min_length=1, max_length=160), view: str | None = None,
    target: str | None = Query(None, max_length=104),
):
    bench = shared_library(request)
    if target and target != bench.bucket:
        raise HTTPException(410, "该引用的 ATM-Bench 来源已变更。")
    mime = preview_type(key) if view == "media" else None
    if view == "text" and key.startswith("email/"):
        mime = "text/plain; charset=utf-8"
    byte_range = request.headers.get("range")
    if byte_range and not re.fullmatch(r"bytes=(?:\d{1,18}-\d{0,18}|-\d{1,18})", byte_range):
        raise HTTPException(416, "无效的播放范围。")
    if mime and mime.startswith("video/"):
        if local := bench.local_original(bench.metadata(key, version)):
            return FileResponse(local, media_type=mime, background=BackgroundTask(bench.close))
        bench.close()
    try:
        original = bench.original(key, version, byte_range)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(410, "Graphon 中的此版本已不可用。") from None
        raise

    def chunks():
        with original:
            yield from original.iter_content(65536)

    disposition = "inline" if mime else "attachment"
    headers = {"Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(key.rsplit('/', 1)[-1], safe='')}"}
    for name in ("Content-Length", "Content-Range", "Accept-Ranges"):
        if name in original.headers:
            headers[name] = original.headers[name]
    return StreamingResponse(chunks(), status_code=original.status_code, media_type=mime or "application/octet-stream", headers=headers)


@app.put("/api/uploads/{upload_id}")
async def upload(
    upload_id: str, request: Request,
    name: str = Query(min_length=1, max_length=180), size: int = Query(gt=0, le=MAX_BYTES),
    key: str | None = Query(default=None, pattern=IDENTIFIER), version: str | None = Query(default=None, pattern=IDENTIFIER),
):
    lib = library(request)
    if not re.fullmatch(IDENTIFIER, upload_id) or bool(key) != bool(version):
        raise HTTPException(400, "上传或文件版本标识无效。")
    if key:
        lib.state.version(lib.owner, key, version)
    name = clean_name(name)
    mime = request.headers.get("content-type", "application/octet-stream")
    if not re.fullmatch(r"[a-zA-Z0-9.+_-]{1,70}/[a-zA-Z0-9.+_-]{1,80}", mime):
        raise HTTPException(400, "无效的文件类型。")
    declared = request.headers.get("content-length")
    if declared is not None and declared != str(size):
        raise HTTPException(400, "上传长度与声明不符。")
    digest = hashlib.sha256()
    total = 0
    with lib.state.temporary() as handle:
        staged = Path(handle.name)
        try:
            async for block in request.stream():
                total += len(block)
                if total > size:
                    raise HTTPException(413, "上传超过声明的文件大小。")
                digest.update(block)
                await run_in_threadpool(handle.write, block)
            if total != size:
                raise HTTPException(400, "上传长度与声明不符。")
            handle.close()
            return await run_in_threadpool(lib.state.save_upload, lib.owner, upload_id, name, mime, total, digest.hexdigest(), staged, key=key, expected=version)
        finally:
            staged.unlink(missing_ok=True)


@app.post("/api/files/retry")
def retry(body: FileVersion, request: Request):
    lib = library(request)
    lib.state.retry(lib.owner, body.key, body.version)
    return {"queued": True}


@app.post("/api/files/remove")
def remove(body: FileVersion, request: Request):
    lib = library(request)
    lib.state.remove(lib.owner, body.key, body.version)
    return {"removed": True}


@app.post("/api/people")
def people(body: FileVersion, request: Request):
    return recognize(library(request), body.key, body.version)


@app.get("/api/source")
def source(request: Request, key: str = Query(pattern=IDENTIFIER), version: str = Query(pattern=IDENTIFIER), view: str | None = None):
    lib = library(request)
    item = lib.metadata(key, version)
    path = lib.raw_path(item)
    mime = preview_type(item["name"]) if view == "media" else None
    if view == "text" and item["name"].lower().endswith(".txt"):
        mime = "text/plain"
    byte_range = request.headers.get("range")
    if byte_range and not re.fullmatch(r"bytes=(?:\d{1,18}-\d{0,18}|-\d{1,18})", byte_range):
        raise HTTPException(416, "无效的播放范围。")
    return FileResponse(path, filename=item["name"], media_type=mime or "application/octet-stream", content_disposition_type="inline" if mime else "attachment")


@app.get("/api/frame")
def frame(
    request: Request, key: str = Query(pattern=IDENTIFIER), version: str = Query(pattern=IDENTIFIER),
    at: float = Query(ge=0, le=3600), quality: Literal["timeline", "normal", "detail"] = "normal",
):
    lib = library(request)
    item = lib.metadata(key, version)
    path = frame_path(lib, item, at, quality)
    if not path.is_file():
        raise HTTPException(404, "该证据帧暂时不可用。")
    return FileResponse(path, media_type="image/jpeg")


@app.get("/api/chats")
def chats(request: Request):
    return request.app.state.chats.list(account(request)["id"])


@app.post("/api/chats")
def start_chat(request: Request):
    return request.app.state.chats.create(account(request)["id"])


@app.post("/api/chats/import")
async def import_chats(request: Request):
    owner = account(request)["id"]
    payload = bytearray()
    async for block in request.stream():
        payload.extend(block)
        if len(payload) > 8 * 1024 * 1024:
            raise HTTPException(413, "单批历史导入上限为 8 MiB。")
    try:
        batch = json.loads(payload)
    except (ValueError, RecursionError):
        raise HTTPException(400, "旧聊天导出文件格式无效。") from None
    return await run_in_threadpool(request.app.state.chats.import_chats, owner, batch)


@app.get("/api/chats/{chat}")
def open_chat(chat: str, request: Request):
    user = account(request)
    return request.app.state.chats.open(user["id"], chat, target_for(user))


@app.post("/api/chats/{chat}")
def update_chat(chat: str, body: ChatChange, request: Request):
    user = account(request)
    if body.scope == "atm-bench" and not target_for(user):
        raise HTTPException(404, "ATM-Bench 当前不可访问。")
    serialize = getattr(body, "model_dump", body.dict)
    request.app.state.chats.update(user["id"], chat, serialize(exclude_unset=True))
    return {"updated": True}


@app.delete("/api/chats/{chat}")
def delete_chat(chat: str, request: Request):
    request.app.state.chats.remove(account(request)["id"], chat)
    return {"removed": True}


@app.post("/api/ask")
def ask(body: Question, request: Request):
    lib = library(request)
    question = body.question.strip()
    if not question:
        raise HTTPException(400, "请输入问题。")
    chats = request.app.state.chats
    bucket = target_for({"username": lib.username})
    share_atm = bool(bucket) and atm_model_allowed()
    current = chats.begin(lib.owner, body.chat, body.id, question, bucket, share_atm)
    if "data" in current:
        return current["data"]
    bench = None
    try:
        item = None
        if current["file"]:
            item = lib.metadata(current["file"])
            if current["version"] != item["version"]:
                raise HTTPException(409, "所选版本已变更，请重新选择。旧回答仍可查看原引用。")
        scope = current.get("scope", "all")
        if bucket and item is None and scope != "personal":
            bench = AtmBench(bucket, lib.state.staging, lib.owner)
        # Retain the submitted query bytes for parity with standalone object search.
        # Chats use their existing normalized question for display and idempotency.
        if scope == "atm-bench" and os.getenv("FOLIO_ATM_BENCH_OBJECT_CATALOG"):
            question = body.question
        data = ask_library(
            lib, question, current["model_history"], item=item,
            bench=bench, include_personal=scope != "atm-bench",
            share_atm=share_atm,
        )
        if current.get("history_target"):
            data["collectionTarget"] = current["history_target"]
    except HTTPException as exc:
        chats.finish(lib.owner, body.chat, body.id, error=detail(exc))
        raise
    except Exception:
        chats.finish(lib.owner, body.chat, body.id, error="取证未完成，请重试。")
        raise
    finally:
        if bench:
            bench.close()
    if not chats.finish(lib.owner, body.chat, body.id, data=data):
        raise HTTPException(404, "该聊天已删除。")
    return data


@app.get("/desk.css", include_in_schema=False)
def stylesheet():
    return FileResponse(HERE / "static" / "desk.css", media_type="text/css")


app.mount("/", StaticFiles(directory=HERE / "private_static", html=True), name="desk")
