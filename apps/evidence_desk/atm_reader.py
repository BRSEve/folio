"""Join ranked ATM-Bench objects to complete, version-bound memory records."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import lru_cache
import json
from pathlib import Path, PurePosixPath

from fastapi import HTTPException

from .atm_bench import AtmCloud, validate_key, validate_version
from .service import evidence, object_path


RECORD_FIELDS = {"text", "caption", "short_caption", "ocr_text", "location_name", "city", "location", "tags"}


@lru_cache(maxsize=4)
def object_catalog(path, modified, bucket):
    """The ingestion catalog contains identities and versions, never answer data."""
    catalog = json.loads(path.read_bytes())
    if catalog["bucket"] != bucket:
        raise ValueError("ATM-Bench object catalog belongs to a different bucket")
    by_key, originals, companions = {}, {}, {}
    for item in catalog["objects"]:
        key = validate_key(item["key"])
        version = validate_version(item["version"])
        mid = item["id"]
        group = companions if key.startswith("metadata/") else originals
        if PurePosixPath(key).stem != mid or mid in group or key in by_key:
            raise ValueError("Ambiguous ATM-Bench object identity")
        group[mid] = (key, version)
        by_key[key] = (mid, version)
    if not companions.keys() <= originals.keys():
        raise ValueError("ATM-Bench companion without original")
    return by_key, originals, companions


@lru_cache(maxsize=8192)
def deposited_fields(bucket, key, version):
    # A process serves one Graphon workspace. Cache only immutable object versions.
    cloud = AtmCloud(bucket)
    if key.startswith(("metadata/", "email/")):
        with cloud.original(key, version) as response:
            body = response.content.decode("utf-8")
        if key.startswith("email/"):
            return {"text": body}
        fields = json.loads(body)
        if fields.pop("memory_id", None) != PurePosixPath(key).stem:
            raise HTTPException(502, "附文记录的记忆 ID 与对象不一致。")
        return fields

    stat = cloud.storage_call("GET", object_path(key, validate_key))
    if (stat.get("key"), stat.get("versionId")) != (key, version):
        raise HTTPException(502, "Graphon 媒体元数据版本与入选版本不一致。")
    return stat["metadata"]


def retrieve(bench, query, catalog_path):
    path = Path(catalog_path)
    by_key, originals, companions = object_catalog(path, path.stat().st_mtime_ns, bench.bucket)
    page = bench.cloud.search_page(query, result_type="object", limit=50)
    selected, ranking = {}, []
    for position, hit in enumerate(page["results"], 1):
        key, version = hit["key"], hit["versionId"]
        if hit["rank"] != position or position > 50:
            raise HTTPException(502, "Graphon 对象排名无效。")
        mid, expected = by_key.get(key, (None, None))
        if mid is None and key.startswith(("email/", "image/", "video/", "metadata/")):
            raise HTTPException(502, "Graphon 对象缺少对应的版本清单记录。")
        if mid is not None and version != expected:
            raise HTTPException(502, "Graphon 对象与入库清单版本不一致。")
        ranking.append({k: hit[k] for k in ("rank", "key", "versionId", "score", "contentType") if k in hit}
                       | {"memoryId": mid})
        if mid is not None and len(selected) < 10:
            selected.setdefault(mid, position)

    def read(mid, rank):
        key, version = originals[mid]
        companion = companions.get(mid)
        fields = deposited_fields(bench.bucket, *(companion or (key, version)))
        record = {"memoryId": mid}
        record.update((k, fields[k]) for k in fields if k in RECORD_FIELDS)
        item = bench.metadata(key, version)
        if item.get("capturedAt"):
            record["folioCapturedAt"] = item["capturedAt"]
        text = fields.get("text") if key.startswith("email/") else json.dumps(fields, ensure_ascii=False, indent=2)
        span = {"key": key, "versionId": version, "unit": "file"}
        source = bench.author(dict(evidence(span, text, item["name"]), memoryId=mid, firstRank=rank))
        if companion:
            source["companion"] = dict(zip(("key", "version"), companion))
        if "folioCapturedAt" in record:
            source["capturedAt"] = record["folioCapturedAt"]
        return record, source

    records, sources = [], []
    if selected:
        with ThreadPoolExecutor(max_workers=min(4, len(selected))) as pool:
            jobs = [pool.submit(copy_context().run, read, mid, rank) for mid, rank in selected.items()]
            for job in jobs:
                record, source = job.result()
                records.append(record)
                sources.append(source)
    audit = {"target": bench.bucket, "query": query, "mode": "hybrid", "resultType": "object", "limit": 50,
             "indexGeneration": page.get("indexGeneration"), "execution": page.get("execution"),
             "results": ranking, "selectedMemoryIds": list(selected)}
    return records, sources, audit, page.get("warnings", [])
