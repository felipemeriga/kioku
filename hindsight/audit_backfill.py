"""Verify the frozen archive and lossless projected content, without inference."""

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


def audit(root):
    manifest_path = root / "source-manifest.json"
    source = json.loads(manifest_path.read_text())
    plan = json.loads((root / "plan.json").read_text())
    assert (
        hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        == plan["source_snapshot_sha256"]
    )
    objects = {obj["sha256"] for obj in source["objects"]}
    objects.update(day["content_sha256"] for day in source["journal_days"])
    for sha in objects:
        with (root / "objects" / sha).open("rb") as handle:
            assert hashlib.file_digest(handle, "sha256").hexdigest() == sha
    db = sqlite3.connect(f"file:{root / 'coverage.sqlite'}?mode=ro", uri=True)
    expected = {
        row[0]: row[1:]
        for row in db.execute(
            'SELECT event_id,body_sha,chunks FROM records WHERE category="content"'
        )
    }
    seen = set()
    current = None
    digest = None
    part = 0
    chunks = 0
    char_offset = 0

    def finish():
        if current is not None:
            assert current not in seen, "Non-contiguous or duplicate event projection"
            assert (digest.hexdigest(), part) == expected[current], (
                "Original text or part coverage changed"
            )
            seen.add(current)

    journal_entries = set()
    for document in plan["documents"]:
        path = root / "planned" / document["file"]
        with path.open("rb") as handle:
            assert (
                hashlib.file_digest(handle, "sha256").hexdigest() == document["sha256"]
            )
        items = 0
        for line in path.open():
            items += 1
            item = json.loads(line)
            assert item["metadata"]["folder_id"] == source["folder"]
            if document["kind"] == "journal":
                for entry in source["journals"]:
                    if entry["journal_date"] == item["metadata"]["journal_date"]:
                        assert (
                            "Journal entry " + entry["entry_id"] + ";"
                            in item["content"]
                        )
                        journal_entries.add(entry["entry_id"])
                continue
            metadata = item["metadata"]
            event = metadata["source_event_id"]
            if event != current:
                finish()
                current, digest, part, char_offset = event, hashlib.sha256(), 0, 0
            assert int(metadata["part"]) == part
            assert metadata["source_object_sha256"] in objects
            assert metadata["source_truncated"] in {"true", "false"}
            assert int(metadata["char_start"]) == char_offset, (
                "Broken original character offset"
            )
            assert int(metadata["char_length"]) == len(item["content"]), (
                "Wrong fragment length"
            )
            char_offset += len(item["content"])
            digest.update(item["content"].encode())
            part += 1
            chunks += 1
        assert items == document["items"]
    finish()
    assert seen == set(expected), "Missing original content events"
    assert len(journal_entries) == len(source["journals"])
    assert chunks == plan["counts"]["original_chunks"]
    result = {
        "source_snapshot_sha256": plan["source_snapshot_sha256"],
        "verified_objects": len(objects),
        "original_content_events": len(seen),
        "original_chunks": chunks,
        "journal_entries": len(journal_entries),
        "lossless_projection": True,
    }
    (root / "source-audit.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result), flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    audit(parser.parse_args().directory)
