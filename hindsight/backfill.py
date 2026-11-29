"""Resumable, hash-verified export of a repository's complete Kioku evidence."""

import argparse
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import httpx


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(args):
    root = Path(args.directory)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    headers = {
        "apikey": os.environ["SUPABASE_SERVICE_KEY"],
        "Authorization": "Bearer " + os.environ["SUPABASE_SERVICE_KEY"],
    }
    base = os.environ["SUPABASE_URL"].rstrip("/")
    with httpx.Client(headers=headers, timeout=120) as client:

        def table(name):
            rows = []
            while True:
                response = client.get(
                    base + "/rest/v1/" + name,
                    params={
                        "select": "*",
                        "folder_id": "eq." + args.folder,
                        "user_id": "eq." + args.owner,
                        "offset": len(rows),
                        "limit": 1000,
                        "order": {
                            "agent_evidence_sessions": "id",
                            "agent_evidence_objects": "session_id,object_id",
                            "agent_journal_search_entries": "journal_date,entry_id",
                            "agent_journal_days": "journal_date",
                        }[name],
                    },
                )
                response.raise_for_status()
                page = response.json()
                rows.extend(page)
                if len(page) < 1000:
                    return rows

        manifest = root / "source-manifest.json"
        if manifest.exists():
            source = json.loads(manifest.read_text())
            if source["owner"] != args.owner or source["folder"] != args.folder:
                raise ValueError("Snapshot authority does not match")
        else:
            sessions = [
                s for s in table("agent_evidence_sessions") if not s["deleted_at"]
            ]
            identities = {s["id"] for s in sessions}
            source = {
                "owner": args.owner,
                "folder": args.folder,
                "snapshot_at": datetime.now(UTC).isoformat(),
                "sessions": sessions,
                "objects": [
                    o
                    for o in table("agent_evidence_objects")
                    if o["committed_revision"] is not None
                    and o["session_id"] in identities
                ],
                "journals": table("agent_journal_search_entries"),
                "journal_days": table("agent_journal_days"),
            }
            manifest.write_text(json.dumps(source))
            manifest.chmod(0o600)

        def download(row, bucket, path, expected):
            target = root / "objects" / expected
            target.parent.mkdir(exist_ok=True)
            if target.exists() and digest(target.read_bytes()) == expected:
                return
            response = client.get(
                base
                + "/storage/v1/object/authenticated/"
                + bucket
                + "/"
                + quote(path, safe="/")
            )
            response.raise_for_status()
            data = response.content
            if bucket == "agent-evidence":
                from services.agent_evidence import decode_stored_object

                data = decode_stored_object(data, row)
                if data is None:
                    raise ValueError(
                        "Stored source failed bounded decompression and checksum"
                    )
            if digest(data) != expected:
                raise ValueError("Source checksum mismatch: " + expected)
            temporary = target.with_suffix(".part")
            temporary.write_bytes(data)
            temporary.chmod(0o600)
            temporary.replace(target)

        jobs = [
            (o, "agent-evidence", o["storage_path"], o["sha256"])
            for o in source["objects"]
        ]
        jobs += [
            (d, "agent-journals", d["storage_path"], d["content_sha256"])
            for d in source["journal_days"]
        ]
        jobs = list({job[3]: job for job in jobs}.values())
        with ThreadPoolExecutor(max_workers=8) as pool:
            for index, _ in enumerate(pool.map(lambda job: download(*job), jobs), 1):
                if index % 100 == 0 or index == len(jobs):
                    print(
                        json.dumps(
                            {"phase": "download", "verified": index, "total": len(jobs)}
                        ),
                        flush=True,
                    )
    print(
        json.dumps(
            {
                "phase": "snapshot",
                "sessions": len(source["sessions"]),
                "objects": len(source["objects"]),
                "journals": len(source["journals"]),
                "journal_days": len(source["journal_days"]),
            }
        ),
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["snapshot"])
    parser.add_argument("--owner", required=True)
    parser.add_argument("--folder", required=True)
    parser.add_argument("--directory", required=True)
    args = parser.parse_args()
    snapshot(args)


if __name__ == "__main__":
    main()
