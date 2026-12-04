"""Persistent owners, file versions and work queue for one Folio host."""

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from uuid import uuid4

from fastapi import HTTPException


HERE = Path(__file__).resolve().parent
IDENTIFIER = r"^[a-f0-9]{32}$"
SESSION_SECONDS = 7 * 24 * 3600

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password TEXT NOT NULL, bucket TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(id), expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(id),
    current TEXT NOT NULL, removed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS files_owner ON files(owner, removed, id);
CREATE TABLE IF NOT EXISTS versions (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(id),
    file TEXT NOT NULL REFERENCES files(id), request TEXT NOT NULL,
    name TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL,
    sha256 TEXT NOT NULL, created TEXT NOT NULL, cloud_key TEXT NOT NULL,
    cloud_version TEXT, state TEXT NOT NULL DEFAULT 'queued', stage TEXT,
    error TEXT, purged INTEGER NOT NULL DEFAULT 0,
    summary_state TEXT NOT NULL DEFAULT 'queued', summary_data TEXT, summary_error TEXT, captured_at TEXT,
    UNIQUE(owner, request), UNIQUE(owner, cloud_key)
);
CREATE INDEX IF NOT EXISTS versions_owner_file ON versions(owner, file, id);
CREATE INDEX IF NOT EXISTS versions_owner_hash ON versions(owner, sha256) WHERE purged = 0;
CREATE TABLE IF NOT EXISTS jobs (
    version TEXT NOT NULL REFERENCES versions(id), kind TEXT NOT NULL,
    owner TEXT NOT NULL REFERENCES users(id), due REAL NOT NULL,
    lease TEXT, lease_until REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(version, kind)
);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs(due, lease_until);
CREATE TRIGGER IF NOT EXISTS omit_deferred_summary
BEFORE INSERT ON jobs WHEN NEW.kind = 'summary' AND EXISTS (
    SELECT 1 FROM versions WHERE id = NEW.version AND owner = NEW.owner AND summary_state = 'deferred'
)
BEGIN
    SELECT RAISE(IGNORE);
END;
CREATE TABLE IF NOT EXISTS legacy_versions (
    bucket TEXT NOT NULL, object_key TEXT NOT NULL, object_version TEXT NOT NULL,
    owner TEXT NOT NULL REFERENCES users(id), version TEXT NOT NULL REFERENCES versions(id),
    PRIMARY KEY(bucket, object_key, object_version)
);
CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(id), title TEXT NOT NULL,
    draft TEXT NOT NULL DEFAULT '', file TEXT, version TEXT, updated REAL NOT NULL,
    imported TEXT, scope TEXT NOT NULL DEFAULT 'all', UNIQUE(owner, imported)
);
CREATE INDEX IF NOT EXISTS chats_owner ON chats(owner, updated DESC);
CREATE TABLE IF NOT EXISTS turns (
    position INTEGER PRIMARY KEY, chat TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    owner TEXT NOT NULL REFERENCES users(id), id TEXT NOT NULL, question TEXT NOT NULL,
    state TEXT NOT NULL, data TEXT, error TEXT, UNIQUE(chat, id)
);
CREATE INDEX IF NOT EXISTS turns_chat ON turns(chat, owner, position);
"""


def password_hash(password, salt=None):
    salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=2**16, r=8, p=1, maxmem=96 * 1024**2
    )
    return salt.hex() + ":" + digest.hex()


def digest_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def key_id(value):
    if not re.fullmatch(IDENTIFIER, value):
        raise HTTPException(400, "无效的文件或版本标识。")
    return value


class State:
    def __init__(self, root=None):
        self.root = Path(root or os.getenv("FOLIO_DATA_DIR") or HERE / "data").expanduser().resolve()
        if any(self.root.is_relative_to(HERE / name) for name in ("static", "private_static")):
            raise RuntimeError("Folio 数据目录须位于静态目录之外。")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.stat().st_mode & 0o077:
            raise RuntimeError("Folio 数据目录需要仅服务账户可访问（0700）。")
        self.staging = self.root / "staging"
        self.staging.mkdir(mode=0o700, exist_ok=True)
        self.database = self.root / "folio.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
        with self.connect(write=True) as db:
            if "scope" not in {row["name"] for row in db.execute("PRAGMA table_info(chats)")}:
                db.execute("ALTER TABLE chats ADD COLUMN scope TEXT NOT NULL DEFAULT 'all'")
            if "captured_at" not in {row["name"] for row in db.execute("PRAGMA table_info(versions)")}:
                db.execute("ALTER TABLE versions ADD COLUMN captured_at TEXT")
        self.dummy_password = password_hash("invalid-account", bytes(16))

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def add_user(self, username, password, bucket):
        username = username.strip()
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", username):
            raise ValueError("账户名需要 1–64 个字母、数字或 ._- 字符，且以字母或数字开头。")
        if not 12 <= len(password) <= 256:
            raise ValueError("密码需要 12–256 个字符。")
        if not re.fullmatch(r"bkt[a-zA-Z0-9_-]{5,100}", bucket):
            raise ValueError("请填写 Graphon 私有索引桶 ID。")
        if bucket == os.getenv("FOLIO_ATM_BENCH_BUCKET_ID", "").strip():
            raise ValueError("个人账户需要独立于 ATM-Bench 的桶。")
        owner = uuid4().hex
        try:
            with self.connect(write=True) as db:
                db.execute("INSERT INTO users VALUES (?, ?, ?, ?)", (owner, username, password_hash(password), bucket))
        except sqlite3.IntegrityError as exc:
            raise ValueError("账户名或 Graphon 桶已分配。") from exc
        return owner

    def user(self, username):
        with self.connect() as db:
            row = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
            return dict(row) if row else None

    def login(self, username, password):
        found = self.user(username)
        stored = found["password"] if found else self.dummy_password
        salt = bytes.fromhex(stored.split(":")[0])
        if not hmac.compare_digest(password_hash(password, salt), stored) or not found:
            raise HTTPException(401, "账户名或密码错误。")
        token = secrets.token_urlsafe(32)
        with self.connect(write=True) as db:
            db.execute("DELETE FROM sessions WHERE expires <= ?", (time.time(),))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (digest_token(token), found["id"], time.time() + SESSION_SECONDS))
        return token

    def logout(self, token):
        if token:
            with self.connect(write=True) as db:
                db.execute("DELETE FROM sessions WHERE token = ?", (digest_token(token),))

    def authenticate(self, token):
        if token and len(token) <= 128:
            with self.connect() as db:
                row = db.execute(
                    """SELECT u.id, u.username, u.bucket FROM sessions s JOIN users u ON s.owner = u.id
                       WHERE s.token = ? AND s.expires > ?""", (digest_token(token), time.time())
                ).fetchone()
                if row:
                    return dict(row)
        raise HTTPException(401, "请先登录。")

    def blob(self, owner, version):
        return self.root / "originals" / key_id(owner) / key_id(version)

    def cache_dir(self, owner, version):
        return self.root / "frames" / key_id(owner) / key_id(version)

    def temporary(self):
        return NamedTemporaryFile(dir=self.staging, prefix="upload-", delete=False)

    @staticmethod
    def public(row):
        return {
            "key": row["file"], "version": row["id"], "name": row["name"], "type": row["mime"],
            "size": row["size"], "sha256": row["sha256"], "created": row["created"],
            "capturedAt": row["captured_at"],
            "stored": True, "state": row["state"], "stage": row["stage"], "error": row["error"],
            "summaryState": row["summary_state"], "summaryError": row["summary_error"],
        }

    def versions(self, owner, limit=-1, offset=0):
        with self.connect() as db:
            rows = db.execute(
                """SELECT v.* FROM files f JOIN versions v ON v.id = f.current AND v.owner = f.owner
                   WHERE f.owner = ? AND f.removed = 0 AND v.purged = 0 ORDER BY v.created DESC, v.id LIMIT ? OFFSET ?""",
                (owner, limit, offset),
            ).fetchall()
            return [dict(row) for row in rows]

    def version(self, owner, key, version=None):
        key_id(key)
        if version:
            key_id(version)
        with self.connect() as db:
            row = db.execute(
                """SELECT v.*, f.removed FROM files f JOIN versions v ON v.file = f.id AND v.owner = f.owner
                   WHERE f.owner = ? AND f.id = ? AND v.id = COALESCE(?, f.current)
                   AND (? IS NOT NULL OR f.removed = 0)""", (owner, key, version, version)
            ).fetchone()
        if row is None:
            raise HTTPException(404, "没有找到该文件版本。")
        if row["purged"]:
            raise HTTPException(410, "版本已删除。")
        return dict(row)

    def original_path(self, owner, key, version):
        row = self.version(owner, key, version)
        path = self.blob(owner, row["id"])
        if not path.is_file() or path.stat().st_size != row["size"]:
            raise HTTPException(503, "此版本的主机原件暂时不可用。")
        return path

    def save_upload(self, owner, request, name, mime, size, sha256, staged, *, key=None, expected=None, legacy=None,
                    album=False, captured_at=None):
        # A durable blob precedes its version row and jobs. Failed commits remove their new blob.
        version = uuid4().hex
        moved = None
        try:
            with self.connect(write=True) as db:
                if album:
                    duplicate = db.execute(
                        """SELECT v.* FROM versions v JOIN files f ON f.id = v.file AND f.owner = v.owner
                           WHERE v.owner = ? AND v.sha256 = ? AND v.purged = 0
                           ORDER BY f.removed, v.id <> f.current, v.created, v.id LIMIT 1""",
                        (owner, sha256),
                    ).fetchone()
                    if duplicate:
                        return dict(self.public(duplicate), reused=True)
                prior = db.execute("SELECT * FROM versions WHERE owner = ? AND request = ?", (owner, request)).fetchone()
                if prior:
                    if album and prior["purged"]:
                        raise HTTPException(410, "该原件曾按策略清除。")
                    if prior["sha256"] != sha256 or prior["name"] != name or prior["mime"] != mime or (key and key != prior["file"]):
                        raise HTTPException(409, "该上传标识已用于其他内容。")
                    return self.public(prior)
                if legacy:
                    prior_owner = db.execute(
                        "SELECT owner FROM legacy_versions WHERE bucket = ? AND object_key = ? AND owner != ?",
                        (*legacy[:2], owner),
                    ).fetchone()
                    if prior_owner:
                        raise HTTPException(409, "旧版本已有归属记录。")
                if key:
                    current = db.execute("SELECT current FROM files WHERE owner = ? AND id = ? AND removed = 0", (owner, key)).fetchone()
                    if current is None:
                        raise HTTPException(404, "没有找到该文件。")
                    if current["current"] != expected:
                        raise HTTPException(409, "文件版本已更新，请刷新后再上传。")
                else:
                    key = uuid4().hex
                    db.execute("INSERT INTO files(id, owner, current) VALUES (?, ?, ?)", (key, owner, version))
                dest = self.blob(owner, version)
                dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with staged.open("rb") as handle:
                    os.fsync(handle.fileno())
                os.replace(staged, dest)
                moved = dest
                fd = os.open(dest.parent, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                db.execute(
                    """INSERT INTO versions(id, owner, file, request, name, mime, size, sha256, created, cloud_key, captured_at, summary_state)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (version, owner, key, request, name, mime, size, sha256, datetime.now(timezone.utc).isoformat(),
                     f"desk/{version}/{name}", captured_at, "deferred" if album else "queued"),
                )
                db.execute("UPDATE files SET current = ? WHERE owner = ? AND id = ?", (version, owner, key))
                if legacy:
                    db.execute("INSERT INTO legacy_versions VALUES (?, ?, ?, ?, ?)", (*legacy, owner, version))
                self.enqueue(db, owner, version, "index")
                if not album and (mime.startswith("video/") or Path(name).suffix.lower() in {".mp4", ".mov", ".webm"}):
                    self.enqueue(db, owner, version, "timeline")
                row = db.execute("SELECT * FROM versions WHERE id = ?", (version,)).fetchone()
            return self.public(row)
        except BaseException:
            if moved:
                moved.unlink(missing_ok=True)
            raise
        finally:
            staged.unlink(missing_ok=True)

    @staticmethod
    def enqueue(db, owner, version, kind):
        db.execute("INSERT OR IGNORE INTO jobs(owner, version, kind, due) VALUES (?, ?, ?, ?)", (owner, version, kind, time.time()))

    def remove(self, owner, key, version):
        with self.connect(write=True) as db:
            row = db.execute("SELECT current FROM files WHERE owner = ? AND id = ? AND removed = 0", (owner, key)).fetchone()
            if row is None:
                raise HTTPException(404, "没有找到该文件。")
            if row["current"] != version:
                raise HTTPException(409, "文件版本已更新，请刷新后确认。")
            db.execute("UPDATE files SET removed = 1 WHERE owner = ? AND id = ?", (owner, key))
            db.execute("DELETE FROM jobs WHERE owner = ? AND kind != 'purge' AND version IN (SELECT id FROM versions WHERE owner = ? AND file = ?)", (owner, owner, key))

    def retry(self, owner, key, version):
        current = self.version(owner, key)
        if current["id"] != version:
            raise HTTPException(409, "请重试当前版本。")
        with self.connect(write=True) as db:
            if not db.execute("SELECT 1 FROM files WHERE id = ? AND owner = ? AND current = ? AND removed = 0", (key, owner, version)).fetchone():
                raise HTTPException(409, "文件版本已更新，请刷新。")
            if current["state"] not in {"ready", "unsupported"}:
                self.enqueue(db, owner, version, "index")
                db.execute("UPDATE versions SET state = 'queued', error = NULL WHERE id = ? AND owner = ? AND state = 'failed'", (version, owner))
            if current["state"] in {"ready", "unsupported"} and current["summary_state"] == "failed":
                self.enqueue(db, owner, version, "summary")
                db.execute("UPDATE versions SET summary_state = 'queued', summary_error = NULL WHERE id = ? AND owner = ?", (version, owner))

    def schedule_purge(self, owner, key, version):
        with self.connect(write=True) as db:
            row = db.execute(
                """SELECT f.current, f.removed FROM files f JOIN versions v ON v.file = f.id AND v.owner = f.owner
                   WHERE f.owner = ? AND f.id = ? AND v.id = ?""", (owner, key, version)
            ).fetchone()
            if row is None:
                raise HTTPException(404, "没有找到该文件版本。")
            if not row["removed"] and row["current"] == version:
                raise HTTPException(409, "请先移除文件或上传新版本。")
            db.execute("UPDATE versions SET purged = 1, summary_data = NULL WHERE id = ? AND owner = ?", (version, owner))
            db.execute("DELETE FROM jobs WHERE version = ? AND owner = ? AND kind != 'purge' AND lease_until <= ?", (version, owner, time.time()))
            self.enqueue(db, owner, version, "purge")

    def legacy_version(self, owner, key, version):
        with self.connect() as db:
            rows = db.execute(
                """SELECT v.* FROM legacy_versions l JOIN versions v ON l.version = v.id AND l.owner = v.owner
                   WHERE l.owner = ? AND l.object_key = ? AND l.object_version = ?""", (owner, key, version)
            ).fetchall()
        if len(rows) == 1 and not rows[0]["purged"]:
            return dict(rows[0])
        return None
