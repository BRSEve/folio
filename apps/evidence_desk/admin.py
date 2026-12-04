"""Host-only account provisioning and confirmed migration of the old shared library."""

import argparse
from getpass import getpass
import hashlib
import json
from pathlib import Path
import re
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from requests import RequestException

from .album_import import import_album, load_album
from .library_qa import detail
from .service import Library, MAX_BYTES, check_key, clean_name
from .state import State


def prepare_manifest(state, path, bucket):
    records = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(records, list):
        raise ValueError("迁移清单须是 JSON 数组。")
    prepared, owners = [], {}
    unique = set()
    for row in records:
        username, key, version = (row[field] for field in ("owner", "key", "version"))
        user = state.user(username)
        if not user or user["bucket"] == bucket:
            raise ValueError(f"账户 {username} 尚未配置独立目标桶。")
        check_key(key)
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", version):
            raise ValueError("旧版本标识无效。")
        if row.get("sha256") and not re.fullmatch(r"[a-fA-F0-9]{64}", row["sha256"]):
            raise ValueError("清单中的 SHA-256 无效。")
        if owners.setdefault(key, user["id"]) != user["id"] or (key, version) in unique:
            raise ValueError("一个旧文件只能分配给一个账户，每个旧版本只能出现一次。")
        unique.add((key, version))
        prepared.append((user, key, version, row.get("sha256")))
    return prepared


def migrate(state, bucket, manifest, *, apply):
    records = prepare_manifest(state, manifest, bucket)
    if not apply:
        for user, key, version, _ in records:
            print(user["username"], key, version)
        print(f"已核对 {len(records)} 个指定版本。")
        return
    cloud = Library(bucket)
    for user, key, version, checksum in records:
        owner = user["id"]
        with state.connect() as db:
            prior = db.execute("SELECT owner FROM legacy_versions WHERE bucket = ? AND object_key = ? AND object_version = ?", (bucket, key, version)).fetchone()
            previous = db.execute(
                """SELECT l.owner, f.id, f.current FROM legacy_versions l JOIN versions v ON l.version = v.id AND l.owner = v.owner
                   JOIN files f ON v.file = f.id AND v.owner = f.owner WHERE l.bucket = ? AND l.object_key = ? LIMIT 1""", (bucket, key)
            ).fetchone()
        if (prior and prior["owner"] != owner) or (previous and previous["owner"] != owner):
            raise ValueError(f"旧文件 {key} 已有不同归属。")
        if prior:
            print("已迁移", key, version)
            continue
        digest = hashlib.sha256()
        total = 0
        with state.temporary() as handle:
            staged = Path(handle.name)
            try:
                with cloud.original(key, version) as source:
                    mime = source.headers.get("Content-Type", "application/octet-stream").split(";", 1)[0]
                    if not re.fullmatch(r"[a-zA-Z0-9.+_-]{1,70}/[a-zA-Z0-9.+_-]{1,80}", mime):
                        mime = "application/octet-stream"
                    expected = source.headers.get("Content-Length")
                    for block in source.iter_content(65536):
                        total += len(block)
                        if total > MAX_BYTES:
                            raise ValueError("原件超过 100 MiB。")
                        digest.update(block)
                        handle.write(block)
                if not total or (expected and expected != str(total)) or (checksum and checksum.lower() != digest.hexdigest()):
                    raise ValueError("原件长度或哈希校验失败。")
                handle.close()
                stamp = uuid5(NAMESPACE_URL, json.dumps([bucket, key, version, owner])).hex
                saved = state.save_upload(
                    owner, stamp, clean_name(key.rsplit("/", 1)[-1]), mime, total, digest.hexdigest(), staged,
                    key=previous["id"] if previous else None, expected=previous["current"] if previous else None,
                    legacy=(bucket, key, version),
                )
                print("原件已保存", key, version, saved["key"], saved["version"], saved["sha256"])
            finally:
                staged.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add-user")
    add.add_argument("username")
    add.add_argument("--bucket", required=True)
    move = commands.add_parser("migrate")
    move.add_argument("--bucket", required=True, help="旧共享桶 ID")
    move.add_argument("--manifest", required=True, type=Path)
    move.add_argument("--apply", action="store_true")
    album = commands.add_parser("import-album")
    album.add_argument("username")
    album.add_argument("--root", type=Path, required=True)
    album.add_argument("--manifest", type=Path, required=True)
    album.add_argument("--report", type=Path)
    album.add_argument("--apply", action="store_true")
    purge = commands.add_parser("purge-version")
    purge.add_argument("username")
    purge.add_argument("file")
    purge.add_argument("version")
    purge.add_argument("--confirm-version", required=True)
    args = parser.parse_args()
    try:
        if args.command == "import-album":
            root = args.root.resolve(strict=True)
            records = load_album(args.manifest)
            if args.apply:
                if args.report is None:
                    parser.error("请为本次导入指定新的 --report。")
                print(json.dumps(import_album(State(), args.username, root, records, args.report), ensure_ascii=False))
            else:
                print(json.dumps({"files": len(records), "bytes": sum(r["size"] for r in records)}, ensure_ascii=False))
            return
        state = State()
        if args.command == "add-user":
            password = getpass("新密码：")
            if password != getpass("再次输入："):
                parser.error("两次密码不一致。")
            print("账户已建立", state.add_user(args.username, password, args.bucket))
        elif args.command == "migrate":
            migrate(state, args.bucket, args.manifest, apply=args.apply)
        elif args.command == "purge-version":
            user = state.user(args.username)
            if not user or args.version != args.confirm_version:
                parser.error("账户或确认的版本标识无效。")
            state.schedule_purge(user["id"], args.file, args.version)
            print("版本已标记删除，后台将清除原件和索引对象。")
    except HTTPException as exc:
        parser.error(detail(exc))
    except RequestException:
        parser.error("Graphon 下载未完成。可按同一清单继续迁移。")
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
