"""Persisted, owner-bound Cloud sync and background media work."""

from pathlib import Path
from threading import Event, Thread
from uuid import uuid4
import hashlib
import json
import logging
import os
import shutil
import time

from fastapi import HTTPException
from requests import RequestException

from .library import UserLibrary
from .library_qa import detail, make_summary
from .media import build_timeline
from .service import object_path

log = logging.getLogger(__name__)


class Workers:
    def __init__(self, state, count=None):
        self.state = state
        self.stop = Event()
        if count is None:
            count = min(16, max(1, int(os.getenv("FOLIO_BACKGROUND_WORKERS", "2"))))
        self.threads = [Thread(target=self.run, daemon=True, name=f"folio-jobs-{n}") for n in range(count)]

    def start(self):
        for thread in self.threads:
            thread.start()

    def close(self):
        self.stop.set()
        for thread in self.threads:
            thread.join(timeout=1)

    def claim(self):
        now = time.time()
        with self.state.connect(write=True) as db:
            row = db.execute(
                """SELECT j.*, v.file, u.bucket FROM jobs j
                   JOIN versions v ON j.version = v.id AND j.owner = v.owner
                   JOIN files f ON v.file = f.id AND v.owner = f.owner
                   JOIN users u ON j.owner = u.id
                   WHERE j.due <= ? AND j.lease_until <= ?
                   AND ((v.purged = 0 AND f.removed = 0) OR j.kind = 'purge')
                   AND NOT EXISTS (SELECT 1 FROM jobs other WHERE other.version = j.version AND other.lease_until > ?)
                   ORDER BY CASE j.kind WHEN 'purge' THEN 0 WHEN 'timeline' THEN 1 WHEN 'index' THEN 2 ELSE 3 END, j.due LIMIT 1""",
                (now, now, now),
            ).fetchone()
            if not row:
                return None
            job = dict(row)
            job["lease"] = uuid4().hex
            db.execute("UPDATE jobs SET lease = ?, lease_until = ? WHERE owner = ? AND version = ? AND kind = ?",
                       (job["lease"], now + 420, job["owner"], job["version"], job["kind"]))
            if job["kind"] == "summary":
                db.execute("UPDATE versions SET summary_state = 'running' WHERE owner = ? AND id = ?", (job["owner"], job["version"]))
            return job

    def finish(self, job, updates, *, delay=None, attempts=0, summarize=False):
        with self.state.connect(write=True) as db:
            match = (job["owner"], job["version"], job["kind"], job["lease"])
            row = db.execute(
                """SELECT v.purged, v.summary_state, f.removed FROM jobs j JOIN versions v ON j.version = v.id AND j.owner = v.owner
                   JOIN files f ON v.file = f.id AND v.owner = f.owner
                   WHERE j.owner = ? AND j.version = ? AND j.kind = ? AND j.lease = ?""", match
            ).fetchone()
            if not row:
                return
            if job["kind"] != "purge" and (row["purged"] or row["removed"]):
                delay, updates, summarize = None, {}, False
            if updates:
                assignments = ", ".join(f"{key} = ?" for key in updates)
                db.execute(f"UPDATE versions SET {assignments} WHERE owner = ? AND id = ?", (*updates.values(), job["owner"], job["version"]))
            if delay is None:
                db.execute("DELETE FROM jobs WHERE owner = ? AND version = ? AND kind = ? AND lease = ?", match)
            else:
                db.execute("UPDATE jobs SET due = ?, lease = NULL, lease_until = 0, attempts = ? WHERE owner = ? AND version = ? AND kind = ? AND lease = ?",
                           (time.time() + delay, attempts, *match))
            if summarize and row["summary_state"] != "deferred":
                self.state.enqueue(db, job["owner"], job["version"], "summary")

    def sync(self, lib, item, row, attempts):
        cloud = lib.cloud
        key, size = row["cloud_key"], row["size"]
        if not row["stage"] and not attempts:
            uploaded = cloud.put_version(key, size, row["mime"], lib.raw_path(item))
            return dict(state="indexing", stage="uploaded" if uploaded else "reconcile", error=None), 2, False
        try:
            # A confirmed album object can be present in the index catalog before
            # the per-object metadata route can resolve it.
            lookup = cloud.listed_metadata if row.get("summary_state") == "deferred" else cloud.metadata
            remote = lookup(key)
        except HTTPException as exc:
            if exc.status_code != 404 or row["cloud_version"]:
                raise
            uploaded = cloud.put_version(key, size, row["mime"], lib.raw_path(item))
            return dict(state="indexing", stage="uploaded" if uploaded else "reconcile", error=None), 4, False
        version = remote["version"]
        if size != remote["size"] or (row["cloud_version"] and row["cloud_version"] != version):
            raise HTTPException(409, "Graphon 对象版本或长度与主机记录不符。")
        if not row["cloud_version"] and row["stage"] != "uploaded":
            digest = hashlib.sha256()
            total = 0
            with cloud.original(key, version) as response:
                for chunk in response.iter_content(65536):
                    total += len(chunk)
                    if total > size:
                        raise HTTPException(409, "Graphon 对象长度与主机记录不符。")
                    digest.update(chunk)
            if total != size or digest.hexdigest() != row["sha256"]:
                raise HTTPException(409, "Graphon 对象哈希与主机原件不符。")
        cloud_state = remote["state"]
        updates = dict(cloud_version=version, state=cloud_state, stage=remote["stage"], error=remote["error"])
        if cloud_state in {"failed", "unindexed"}:
            updates.update(state="failed", error=remote["error"] or "Graphon 尚未为该对象建立索引。")
            return updates, None, True
        if cloud_state in {"ready", "unsupported"}:
            return updates, None, True
        updates["state"] = "indexing"
        return updates, 12, False

    def purge(self, lib, job):
        with self.state.connect() as db:
            row = db.execute("SELECT cloud_key FROM versions WHERE owner = ? AND id = ? AND purged = 1", (job["owner"], job["version"])).fetchone()
        if row:
            try:
                lib.cloud.storage_call("DELETE", object_path(row["cloud_key"]))
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
            self.state.blob(job["owner"], job["version"]).unlink(missing_ok=True)
            cache = self.state.cache_dir(job["owner"], job["version"])
            if cache.is_dir():
                shutil.rmtree(cache)

    def process(self, job):
        lib = UserLibrary(self.state, dict(id=job["owner"], bucket=job["bucket"]))
        if job["kind"] == "purge":
            self.purge(lib, job)
            self.finish(job, {})
            return
        row = self.state.version(job["owner"], job["file"], job["version"])
        if row["removed"]:
            self.finish(job, {})
            return
        item = lib.item(row)
        if job["kind"] == "index":
            changes, delay, summarize = self.sync(lib, item, row, job["attempts"])
            self.finish(job, changes, delay=delay, summarize=summarize)
        elif job["kind"] == "timeline":
            build_timeline(lib, item)
            self.finish(job, {})
        else:
            data = make_summary(lib, item)
            self.finish(job, dict(summary_state="ready", summary_data=json.dumps(data, ensure_ascii=False), summary_error=None))

    def failed(self, job, exc):
        attempts = job["attempts"] + 1
        code = exc.status_code if isinstance(exc, HTTPException) else 502
        message = detail(exc) if isinstance(exc, HTTPException) else "后台任务读取失败。"
        retrying = code in {429, 502, 503} and attempts < 3
        changes = {}
        if job["kind"] == "index":
            changes.update(state="indexing" if retrying else "failed", error=message[:500])
        if job["kind"] == "summary":
            changes.update(summary_state="queued" if retrying else "failed", summary_error=message[:500])
        if job["kind"] == "purge":
            # Keep trying physical cleanup after the version is already inaccessible.
            retrying = True
            log.warning("Folio version cleanup is delayed (HTTP %s)", code)
        self.finish(job, changes, delay=min(120, 5 * 2 ** min(attempts, 5)) if retrying else None, attempts=attempts)

    def run(self):
        while not self.stop.is_set():
            try:
                job = self.claim()
                if not job:
                    self.stop.wait(0.6)
                    continue
                try:
                    self.process(job)
                except (HTTPException, RequestException, OSError) as exc:
                    self.failed(job, exc)
                except Exception:
                    log.exception("Folio background task failed")
                    self.failed(job, HTTPException(502, "后台任务未完成。"))
            except Exception:
                log.exception("Folio queue unavailable")
                self.stop.wait(2)
