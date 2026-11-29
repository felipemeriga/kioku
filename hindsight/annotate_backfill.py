"""Attach canonical upstream-truncation flags without rewriting original source text."""

import hashlib
import json
import os
from pathlib import Path

import httpx


def annotate(root):
    source = json.loads((root / "source-manifest.json").read_text())
    plan = json.loads((root / "plan.json").read_text())
    flags = set()
    with httpx.Client(
        base_url=os.environ["SUPABASE_URL"],
        headers={
            "apikey": os.environ["SUPABASE_SERVICE_KEY"],
            "Authorization": "Bearer " + os.environ["SUPABASE_SERVICE_KEY"],
        },
        timeout=120,
    ) as client:
        while True:
            response = client.get(
                "/rest/v1/agent_evidence_events",
                params={
                    "select": "event_id",
                    "user_id": "eq." + source["owner"],
                    "folder_id": "eq." + source["folder"],
                    "source_truncated": "eq.true",
                    "order": "event_id",
                    "limit": 1000,
                    "offset": len(flags),
                },
            )
            response.raise_for_status()
            rows = response.json()
            flags.update(row["event_id"] for row in rows)
            if len(rows) < 1000:
                break
    seen = set()
    for document in plan["documents"]:
        if document["kind"] != "original":
            continue
        path = root / "planned" / document["file"]
        temporary = path.with_suffix(".updated")
        current = None
        position = 0
        with path.open() as original, temporary.open("w") as updated:
            for line in original:
                item = json.loads(line)
                identity = item["metadata"]["source_event_id"]
                if identity != current:
                    current, position = identity, 0
                item["metadata"]["char_start"] = str(position)
                item["metadata"]["char_length"] = str(len(item["content"]))
                position += len(item["content"])
                item["metadata"]["source_truncated"] = str(identity in flags).lower()
                if identity in flags:
                    seen.add(identity)
                updated.write(json.dumps(item, ensure_ascii=False) + "\n")
        temporary.replace(path)
        with path.open("rb") as handle:
            sha = hashlib.file_digest(handle, "sha256").hexdigest()
        document.update(
            sha256=sha,
            bytes=path.stat().st_size,
            document_id="kioku-" + path.stem + "-" + sha[:16],
        )
    if len(seen) != plan["counts"]["upstream_truncated_records"]:
        raise ValueError(
            "Canonical truncation flags disagree with parsed source coverage"
        )
    plan["projection_version"] = 3
    (root / "plan.json").write_text(json.dumps(plan))
    print(json.dumps({"annotated_upstream_truncated_events": len(seen)}), flush=True)


if __name__ == "__main__":
    import sys

    annotate(Path(sys.argv[1]))
