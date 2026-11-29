"""Idempotent manual backfill using Hindsight's durable async operation IDs."""

import argparse
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import httpx


def import_requests(paths, kind, batch_size=512):
    for path in paths:
        with path.open("rb") as source:
            sha = hashlib.file_digest(source, "sha256").hexdigest()
        base_id = "kioku-" + path.stem + "-" + sha[:16]
        items = []
        part = 0
        with path.open() as source:
            for line in source:
                items.append(json.loads(line))
                if kind == "original" and len(items) == batch_size:
                    doc_id = base_id + "-b" + str(batch_size) + "-p" + str(part)
                    yield (
                        sha,
                        doc_id,
                        [dict(item, document_id=doc_id) for item in items],
                    )
                    part += 1
                    items = []
            if items:
                doc_id = (
                    base_id
                    if kind == "journal"
                    else base_id + "-b" + str(batch_size) + "-p" + str(part)
                )
                yield sha, doc_id, [dict(item, document_id=doc_id) for item in items]


def poll_operation(client, path):
    """Retry only safe status reads across a brief pilot restart."""
    for attempt in range(24):
        try:
            response = client.get(path)
            if response.status_code not in {502, 503, 504}:
                response.raise_for_status()
                return response.json()
        except httpx.TransportError:
            if attempt == 23:
                raise
        time.sleep(5)
    raise RuntimeError("Operation status unavailable after bounded retries")


def wire_item(item):
    # Hindsight rejects whitespace-only strings. JSON string encoding preserves
    # every source character reversibly; provenance offsets still refer to the
    # unmodified Kioku original, never this transport representation.
    if isinstance(item.get("content"), str) and not item["content"].strip():
        return dict(
            item,
            content=json.dumps(item["content"], ensure_ascii=False),
            metadata=dict(item["metadata"], source_content_encoding="json-string"),
        )
    return item


def post_source(client, path, **kwargs):
    """Replay only immutable source/operation identities after transient failures."""
    for attempt in range(6):
        try:
            response = client.post(path, **kwargs)
            if response.status_code not in {429, 500, 502, 503, 504} or attempt == 5:
                response.raise_for_status()
                return response
        except httpx.TransportError:
            if attempt == 5:
                raise
        time.sleep(min(2**attempt, 30))
    raise RuntimeError("Source admission unavailable after bounded retries")


def ingest(root, kind, limit=None, batch_size=2048, start_document=1):
    if batch_size < 1 or start_document < 1:
        raise ValueError("Batch size and start document must be positive")
    bank = "c360-lead" if kind == "journal" else "c360-lead-originals"
    db = sqlite3.connect(root / (kind + "-import.sqlite"))
    db.execute(
        "CREATE TABLE IF NOT EXISTS imports(document_id TEXT PRIMARY KEY, sha TEXT, operation_id TEXT, status TEXT, result TEXT)"
    )
    with httpx.Client(
        base_url=os.getenv("HINDSIGHT_BACKFILL_URL", "http://kioku-hindsight:8888"),
        headers={
            "Authorization": "Bearer " + os.environ["HINDSIGHT_API_TENANT_API_KEY"]
        },
        timeout=1800,
    ) as client:
        mission = (
            "Preserve dates, reversals, unresolved status and distinctions between user requests, "
            "agent reports, executed commands and verified outcomes. Attribute journal claims to "
            "the reporting agent; do not infer merges, deployment or success. Keep technical identifiers."
        )
        config = {
            "name": bank,
            "retain_extraction_mode": "concise" if kind == "journal" else "chunks",
            "retain_chunk_size": 12000 if kind == "journal" else 24000,
            "enable_observations": False,  # Restore journal consolidation after bulk admission.
            "retain_mission": mission,
            "reflect_mission": mission,
        }
        response = client.put(f"/v1/default/banks/{bank}", json=config)
        response.raise_for_status()
        paths = sorted((root / "planned").glob(kind + "-*.jsonl"))
        total = (
            len(paths)
            if kind == "journal"
            else sum(
                (sum(1 for _ in path.open()) + batch_size - 1) // batch_size
                for path in paths
            )
        )
        for number, (sha, doc_id, items) in enumerate(
            import_requests(paths, kind, batch_size=batch_size), 1
        ):
            if limit is not None and number > limit:
                break
            if number < start_document:
                continue
            op_id = str(uuid5(NAMESPACE_URL, bank + "/" + doc_id))
            previous = db.execute(
                "SELECT status FROM imports WHERE document_id=?", (doc_id,)
            ).fetchone()
            if previous and previous[0] == "completed":
                continue
            if kind == "original":
                # Hindsight forbids repeated document IDs in async admission.
                # Synchronous retain folds these timestamped source fragments
                # into one bounded document; replay replaces that exact hash.
                start = time.monotonic()
                db.execute(
                    "INSERT OR REPLACE INTO imports VALUES(?,?,?,?,?)",
                    (
                        doc_id,
                        sha,
                        op_id,
                        "processing",
                        "{}",
                    ),
                )
                db.commit()
                print(
                    json.dumps(
                        {
                            "phase": "processing",
                            "kind": kind,
                            "document": number,
                            "total": total,
                            "items": len(items),
                        }
                    ),
                    flush=True,
                )
                response = post_source(
                    client,
                    f"/v1/default/banks/{bank}/memories",
                    json={
                        "items": [wire_item(item) for item in items],
                        "async": False,
                    },
                )
                response.raise_for_status()
                result = response.json()
                if not result.get("success") or result.get("items_count") != len(items):
                    raise RuntimeError("Source batch was not fully acknowledged")
                db.execute(
                    "UPDATE imports SET status=?,result=? WHERE document_id=?",
                    (
                        "completed",
                        json.dumps(result),
                        doc_id,
                    ),
                )
                db.commit()
                print(
                    json.dumps(
                        {
                            "phase": "completed",
                            "kind": kind,
                            "document": number,
                            "total": total,
                            "items": len(items),
                            "seconds": round(time.monotonic() - start, 2),
                        }
                    ),
                    flush=True,
                )
                continue
            # The operation ID makes a lost admission response safe to retry.
            response = post_source(
                client,
                f"/v1/default/banks/{bank}/memories",
                json={
                    "items": items,
                    "async": True,
                    "operation_id": op_id,
                },
            )
            response.raise_for_status()
            admitted = response.json()
            if admitted.get("operation_id") != op_id:
                raise RuntimeError(
                    "Server did not retain the deterministic operation identity"
                )
            db.execute(
                "INSERT OR REPLACE INTO imports VALUES(?,?,?,?,?)",
                (doc_id, sha, op_id, "queued", json.dumps(admitted)),
            )
            db.commit()
            print(
                json.dumps(
                    {
                        "phase": "admitted",
                        "kind": kind,
                        "document": number,
                        "total": total,
                        "items": len(items),
                        "operation_id": op_id,
                    }
                ),
                flush=True,
            )
            start = time.monotonic()
            while True:
                operation = poll_operation(
                    client, f"/v1/default/banks/{bank}/operations/{op_id}"
                )
                status = operation["status"]
                if status in {"completed", "failed", "cancelled"}:
                    db.execute(
                        "UPDATE imports SET status=?,result=? WHERE document_id=?",
                        (status, json.dumps(operation), doc_id),
                    )
                    db.commit()
                    print(
                        json.dumps(
                            {
                                "phase": status,
                                "kind": kind,
                                "document": number,
                                "total": total,
                                "seconds": round(time.monotonic() - start, 2),
                            }
                        ),
                        flush=True,
                    )
                    if status != "completed":
                        raise RuntimeError("Backfill operation failed: " + op_id)
                    break
                time.sleep(3)
    completed = db.execute(
        "SELECT count(*) FROM imports WHERE status='completed'"
    ).fetchone()[0]
    print(
        json.dumps(
            {
                "phase": "finished" if completed == total else "partial",
                "kind": kind,
                "completed_parts": completed,
                "target_parts": total,
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("kind", choices=["journal", "original"])
    parser.add_argument("--limit", type=int)
    parser.add_argument("--batch-size", type=int, default=2048)
    parser.add_argument("--start-document", type=int, default=1)
    args = parser.parse_args()
    ingest(args.directory, args.kind, args.limit, args.batch_size, args.start_document)
