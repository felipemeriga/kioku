"""Read-only PyAirbyte probes; source credentials are never printed or stored by this script."""

import argparse
import importlib.metadata
import json
import os
import subprocess
import time
from pathlib import Path

os.environ["DO_NOT_TRACK"] = "1"
os.environ["AIRBYTE_ENABLE_UNSAFE_CODE"] = "true"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--manifests", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--provider", choices=["github", "notion"], required=True)
    args = p.parse_args()
    os.umask(0o077)
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    runtime = args.output / "runtime"
    runtime.mkdir(exist_ok=True, mode=0o700)
    os.environ["AIRBYTE_TEMP_DIR"] = str(runtime)
    import airbyte
    import requests

    provider = args.provider
    if provider == "github":
        token = subprocess.check_output(["gh", "auth", "token"], text=True).strip()
        config = {
            "credentials": {
                "option_title": "PAT Credentials",
                "personal_access_token": token,
            },
            "repositories": ["felipemeriga/kioku"],
            "start_date": "2026-11-28T00:00:00Z",
            "num_workers": 1,
        }
        stream = "pull_requests"
    else:
        remote = """
import json
from db.client import get_supabase
from services.crypto import decrypt_secret
sb=get_supabase()
for r in sb.table("notion_sync_configs").select("user_id,integration_token_encrypted,notion_page_id").execute().data or []:
 if sb.auth.admin.get_user_by_id(r["user_id"]).user.email == "felipe.meriga@gmail.com":
  print(json.dumps({"token":decrypt_secret(r["integration_token_encrypted"]),"page_id":r["notion_page_id"]}));break
"""
        auth = json.loads(
            subprocess.check_output(
                [
                    "ssh",
                    "meriga-server",
                    "docker exec -i kioku-backend /app/.venv/bin/python -",
                ],
                input=remote,
                text=True,
                timeout=45,
            )
        )
        token = auth["token"]
        config = {
            "credentials": {"auth_type": "token", "token": token},
            "start_date": "1970-01-01T00:00:00.000Z",
            "num_workers": 1,
        }
        stream = "blocks"
    source = airbyte.get_source(
        f"source-{provider}",
        config=config,
        source_manifest=args.manifests / provider / "manifest.yaml",
        streams=[stream],
    )
    result = {
        "provider": provider,
        "pyairbyte": importlib.metadata.version("airbyte"),
        "stream": stream,
    }
    start = time.monotonic()
    records = list(
        source.get_records(
            stream,
            limit=5 if provider == "github" else 2000,
            prune_undeclared_fields=False,
        )
    )
    result["seconds"] = round(time.monotonic() - start, 3)
    result["records"] = len(records)
    (args.output / f"{provider}-records.json").write_text(
        json.dumps(records, indent=2, default=str)
    )
    if provider == "github":
        checks = []
        for record in records:
            ref = json.loads(
                subprocess.check_output(
                    ["gh", "api", f"repos/felipemeriga/kioku/pulls/{record['number']}"],
                    text=True,
                )
            )
            checks.append(
                {
                    "number": record["number"],
                    "title": record.get("title") == ref["title"],
                    "merged_at": record.get("merged_at") == ref["merged_at"],
                    "head": record.get("head", {}).get("ref") == ref["head"]["ref"],
                    "base": record.get("base", {}).get("ref") == ref["base"]["ref"],
                    "updated_at": record.get("updated_at") == ref["updated_at"],
                }
            )
        result["checks"] = checks
    else:
        headers = {"Authorization": f"Bearer {token}", "Notion-Version": "2025-09-03"}

        def children(block_id):
            found = []
            cursor = None
            while True:
                params = {"page_size": 100}
                if cursor:
                    params["start_cursor"] = cursor
                response = requests.get(
                    f"https://api.notion.com/v1/blocks/{block_id}/children",
                    headers=headers,
                    params=params,
                    timeout=30,
                )
                response.raise_for_status()
                payload = response.json()
                found.extend(payload["results"])
                if not payload.get("has_more"):
                    return found
                cursor = payload["next_cursor"]

        root = children(auth["page_id"])
        nested = next(b for b in root if b.get("has_children"))
        sample = children(nested["id"])
        ids = {r["id"] for r in records}
        result["root_expected"] = len(root)
        result["root_found_in_blocks"] = sum(r["id"] in ids for r in root)
        result["sample_children_expected"] = len(sample)
        result["sample_children_found"] = sum(r["id"] in ids for r in sample)
        pages = list(
            source.get_records("pages", limit=1000, prune_undeclared_fields=False)
        )
        page_ids = {r["id"] for r in pages}
        result["pages"] = len(pages)
        result["root_child_pages"] = sum(r["type"] == "child_page" for r in root)
        result["root_found_in_blocks_or_pages"] = sum(
            r["id"] in ids | page_ids for r in root
        )
        pending = [auth["page_id"]]
        seen = set()
        reference = []
        while pending and len(seen) < 200:
            parent_id = pending.pop()
            if parent_id in seen:
                continue
            seen.add(parent_id)
            batch = children(parent_id)
            reference.extend(batch)
            pending.extend(b["id"] for b in batch if b.get("has_children"))
            time.sleep(0.35)
        expected_ids = {
            b["id"]
            for b in reference
            if b["type"] not in {"child_page", "child_database", "ai_block"}
        }
        result["reference_containers"] = len(seen)
        result["reference_truncated"] = bool(pending)
        result["reference_content_blocks"] = len(expected_ids)
        result["reference_content_blocks_found"] = len(expected_ids & ids)
        result["reference_missing_ids"] = sorted(expected_ids - ids)
        result["block_parent_preserved"] = all(r.get("parent") for r in records)
        (args.output / "notion-direct-reference.json").write_text(
            json.dumps(reference, indent=2)
        )
        result["limit_reached"] = len(records) == 2000
    (args.output / f"{provider}-results.json").write_text(
        json.dumps(result, indent=2) + "\n"
    )
    if provider == "github":
        result["assertions"] = {
            f"pr_{c['number']}_{key}": value
            for c in result["checks"]
            for key, value in c.items()
            if key != "number"
        }
        result["assertions"]["merged_field_present"] = all(
            "merged_at" in r for r in records
        )
    else:
        result["assertions"] = {
            "sample_children_complete": result["sample_children_expected"]
            == result["sample_children_found"],
            "all_root_items_present_across_pages_and_blocks": result[
                "root_found_in_blocks_or_pages"
            ]
            == result["root_expected"],
            "reference_complete": not result["reference_truncated"],
            "all_content_blocks_present": not result["reference_missing_ids"],
            "parents_preserved": result["block_parent_preserved"],
            "record_limit_not_reached": not result["limit_reached"],
        }
    (args.output / f"{provider}-results.json").write_text(
        json.dumps(result, indent=2) + "\n"
    )
    print(json.dumps(result), flush=True)
    return not all(result["assertions"].values())


if __name__ == "__main__":
    raise SystemExit(main())
