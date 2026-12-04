"""Server-side chats and version-bound evidence snapshots."""

import json
import math
import time
from uuid import uuid4

from fastapi import HTTPException

from .atm_bench import TITLE
from .service import CITATION, evidence


class Conversations:
    def __init__(self, state):
        self.state = state

    @staticmethod
    def owned(db, owner, chat):
        row = db.execute("SELECT * FROM chats WHERE owner = ? AND id = ?", (owner, chat)).fetchone()
        if row is None:
            raise HTTPException(404, "没有找到该聊天。")
        return row

    def recover(self):
        with self.state.connect(write=True) as db:
            db.execute("UPDATE turns SET state = 'failed', error = '服务已重启，请重新提交此问题。' WHERE state = 'running'")

    def create(self, owner):
        chat = uuid4().hex
        with self.state.connect(write=True) as db:
            db.execute("INSERT INTO chats(id, owner, title, updated) VALUES (?, ?, '新聊天', ?)", (chat, owner, time.time()))
        return {"id": chat, "title": "新聊天"}

    def list(self, owner):
        with self.state.connect() as db:
            rows = db.execute("SELECT id, title, updated FROM chats WHERE owner = ? ORDER BY updated DESC", (owner,)).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def permitted(data, atm_target):
        return not data or (data.get("collectionTarget") in (None, atm_target) and all(
            source.get("collection") != TITLE or (atm_target and source.get("collectionTarget") == atm_target)
            for source in data["evidence"]
        ))

    def open(self, owner, chat, atm_target=None):
        with self.state.connect() as db:
            row = self.owned(db, owner, chat)
            turns = db.execute("SELECT id, question, state, data, error FROM turns WHERE owner = ? AND chat = ? ORDER BY position", (owner, chat)).fetchall()
            deleted = set()
            for turn in turns:
                if turn["data"]:
                    data = json.loads(turn["data"])
                    deleted.update(s["version"] for s in data["evidence"])
            if deleted:
                deleted = {r[0] for r in db.execute("SELECT id FROM versions WHERE owner = ? AND purged = 1", (owner,))} & deleted
        file = None
        if row["file"]:
            try:
                version = self.state.version(owner, row["file"], row["version"])
                file = {"key": row["file"], "version": row["version"], "name": version["name"]}
            except HTTPException:
                # Keep the selected version until the user explicitly changes scope.
                file = {"key": row["file"], "version": row["version"], "name": "原选择不可用"}
        history = []
        for turn in turns:
            data = json.loads(turn["data"]) if turn["data"] else None
            if not self.permitted(data, atm_target):
                history.append(dict(turn, data=None, state="failed", error="此回答的 ATM-Bench 证据当前不可访问。"))
                continue
            if data and deleted:
                for source in data["evidence"]:
                    if source["version"] in deleted:
                        source["available"] = False
            history.append(dict(turn, data=data))
        return dict(id=row["id"], title=row["title"], draft=row["draft"], file=file, scope=row["scope"], turns=history)

    def update(self, owner, chat, changes):
        updated = {}
        for field in ("title", "draft"):
            if field in changes and changes[field] is not None:
                updated[field] = changes[field]
        if changes.get("scope"):
            updated.update(scope=changes["scope"], file=None, version=None)
        if "file" in changes:
            selected = changes["file"]
            if selected:
                latest = self.state.version(owner, selected["key"])
                if latest["id"] != selected["version"]:
                    raise HTTPException(409, "所选版本已变更，请刷新后重新选择。")
            updated.update(file=selected["key"] if selected else None, version=selected["version"] if selected else None)
            if selected:
                updated["scope"] = "all"
        with self.state.connect(write=True) as db:
            self.owned(db, owner, chat)
            if updated:
                columns = ", ".join(f"{key} = ?" for key in updated)
                db.execute(f"UPDATE chats SET {columns}, updated = ? WHERE owner = ? AND id = ?", (*updated.values(), time.time(), owner, chat))

    def remove(self, owner, chat):
        with self.state.connect(write=True) as db:
            self.owned(db, owner, chat)
            db.execute("DELETE FROM chats WHERE owner = ? AND id = ?", (owner, chat))

    def begin(self, owner, chat, turn, question, atm_target=None, share_atm=False):
        with self.state.connect(write=True) as db:
            row = self.owned(db, owner, chat)
            prior = db.execute("SELECT question, state, data FROM turns WHERE owner = ? AND chat = ? AND id = ?", (owner, chat, turn)).fetchone()
            if prior and prior["question"] != question:
                raise HTTPException(409, "该提交标识已用于另一个问题。")
            if prior and prior["state"] == "ready":
                data = json.loads(prior["data"])
                if not self.permitted(data, atm_target):
                    raise HTTPException(404, "此回答的 ATM-Bench 证据当前不可访问。")
                return {"data": data}
            if row["scope"] == "atm-bench" and not atm_target:
                raise HTTPException(404, "ATM-Bench 当前不可访问，请重新选择证据范围。")
            if db.execute("SELECT 1 FROM turns WHERE chat = ? AND owner = ? AND state = 'running'", (chat, owner)).fetchone():
                raise HTTPException(409, "此聊天已有问题正在回答。")
            previous = db.execute(
                """SELECT question, data FROM turns WHERE chat = ? AND owner = ? AND state = 'ready'
                   ORDER BY position""", (chat, owner)
            ).fetchall()
            if prior:
                newer = db.execute(
                    "SELECT 1 FROM turns WHERE chat = ? AND owner = ? AND position > (SELECT position FROM turns WHERE chat = ? AND id = ?)",
                    (chat, owner, chat, turn),
                ).fetchone()
                if newer:
                    raise HTTPException(409, "该问题后已有消息，请重新提交。")
                db.execute("UPDATE turns SET state = 'running', error = NULL WHERE owner = ? AND chat = ? AND id = ?", (owner, chat, turn))
            else:
                db.execute("INSERT INTO turns(chat, owner, id, question, state) VALUES (?, ?, ?, ?, 'running')", (chat, owner, turn, question))
            title = question[:32] if row["title"] == "新聊天" and not previous else row["title"]
            db.execute("UPDATE chats SET title = ?, draft = '', updated = ? WHERE owner = ? AND id = ?", (title, time.time(), owner, chat))
        model_history = []
        history_target = None
        for old in previous:
            data = json.loads(old["data"])
            if not self.permitted(data, None):
                if not (share_atm and not row["file"] and row["scope"] != "personal" and self.permitted(data, atm_target)):
                    continue
                history_target = atm_target
            model_history.extend([dict(role="user", content=old["question"]), dict(role="assistant", content=data["answer"])])
        return dict(file=row["file"], version=row["version"], scope=row["scope"],
                    model_history=model_history, history_target=history_target)

    def finish(self, owner, chat, turn, data=None, error=None):
        with self.state.connect(write=True) as db:
            saved = db.execute(
                """UPDATE turns SET state = ?, data = ?, error = ?
                   WHERE owner = ? AND chat = ? AND id = ? AND state = 'running'""",
                ("ready" if data is not None else "failed", json.dumps(data, ensure_ascii=False) if data is not None else None, error, owner, chat, turn),
            )
            if saved.rowcount:
                db.execute("UPDATE chats SET updated = ? WHERE owner = ? AND id = ?", (time.time(), owner, chat))
            return bool(saved.rowcount)

    def migrate_source(self, owner, source):
        if not isinstance(source, dict) or not all(isinstance(source.get(k), str) for k in ("key", "version", "text")):
            return None
        row = self.state.legacy_version(owner, source["key"], source["version"])
        span = source.get("span")
        if not row or not isinstance(span, dict) or span.get("unit") not in {"file", "chars", "pages", "image", "frame", "seconds", "cells"}:
            return None
        checked = dict(key=row["file"], versionId=row["id"], unit=span["unit"])
        for field in ("start", "end"):
            value = span.get(field)
            if isinstance(value, (int, float)) and 0 <= value <= 1e9 and math.isfinite(value):
                checked[field] = value
        if checked["unit"] in {"chars", "pages", "seconds", "frame"} and ("start" not in checked or (checked["unit"] != "frame" and "end" not in checked)):
            return None
        for field in ("sheet", "cells"):
            if isinstance(span.get(field), str):
                checked[field] = span[field][:160]
        if checked["unit"] == "cells" and not all(f in checked for f in ("sheet", "cells")):
            return None
        return evidence(checked, source["text"][:4500], row["name"])

    def import_chats(self, owner, batch):
        if not isinstance(batch, list) or len(batch) > 100:
            raise HTTPException(400, "每批最多导入 100 个聊天。")
        imported = skipped = held = 0
        for chat in batch:
            if not isinstance(chat, dict) or not isinstance(chat.get("id"), str) or not 1 <= len(chat["id"]) <= 160 or not isinstance(chat.get("turns"), list) or len(chat["turns"]) > 500:
                raise HTTPException(400, "旧聊天记录格式无效。")
            title = str(chat.get("title") or "旧聊天")[:100]
            converted = []
            for turn in chat["turns"]:
                if not isinstance(turn, dict) or not isinstance(turn.get("question"), str) or not turn["question"].strip():
                    continue
                question, data = turn["question"][:4000], turn.get("data")
                saved = None
                if isinstance(data, dict) and isinstance(data.get("evidence"), list) and isinstance(data.get("answer"), str):
                    sources = [self.migrate_source(owner, s) for s in data["evidence"]]
                    message = data["answer"][:24000]
                    cited = list(dict.fromkeys(int(i) for i in CITATION.findall(message)))
                    if sources and all(sources) and cited and all(1 <= i <= len(sources) for i in cited):
                        saved = dict(answer=message, evidence=sources, cited=cited, warnings=[{"message": "来自浏览器历史记录。"}], coverage=[], mode="imported", model=None)
                converted.append((question, saved))
            with self.state.connect(write=True) as db:
                chat_id = uuid4().hex
                added = db.execute("INSERT OR IGNORE INTO chats(id, owner, title, updated, imported) VALUES (?, ?, ?, ?, ?)", (chat_id, owner, title, time.time(), chat["id"]))
                if not added.rowcount:
                    skipped += 1
                    continue
                imported += 1
                for question, data in converted:
                    held += data is None
                    db.execute(
                        "INSERT INTO turns(chat, owner, id, question, state, data, error) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (chat_id, owner, uuid4().hex, question, "ready" if data else "failed", json.dumps(data, ensure_ascii=False) if data else None, None if data else "旧回答的引用权限或版本尚未核实。"),
                    )
        return dict(imported=imported, skipped=skipped, held=held)
