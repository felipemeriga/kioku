"""Bounded read-only Notion probe; credentials stay in subprocess memory, never artifacts."""

import argparse
import itertools
import json
import os
import subprocess
import sys
from pathlib import Path

REMOTE = """
import json
from db.client import get_supabase
from services.crypto import decrypt_secret
sb = get_supabase()
rows = sb.table("notion_sync_configs").select("user_id,integration_token_encrypted,notion_page_id").execute().data or []
for row in rows:
    user = sb.auth.admin.get_user_by_id(row["user_id"]).user
    if user.email == "felipe.meriga@gmail.com":
        print(json.dumps({"token": decrypt_secret(row["integration_token_encrypted"]), "page_id": row["notion_page_id"]}))
        break
else:
    print(json.dumps({"unavailable": True}))
"""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--sources", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    os.umask(0o077)
    os.environ["RUNTIME__DLTHUB_TELEMETRY"] = "false"
    sys.path.insert(0, str(args.sources / "sources"))
    import dlt
    import requests
    from notion import notion_databases, notion_pages
    from notion.helpers.client import NotionClient

    proc = subprocess.run(
        [
            "ssh",
            "meriga-server",
            "docker exec -i kioku-backend /app/.venv/bin/python -",
        ],
        check=False,
        input=REMOTE,
        text=True,
        capture_output=True,
        timeout=45,
    )
    if proc.returncode:
        result = {"status": "credential_access_failed", "returncode": proc.returncode}
    else:
        auth = json.loads(proc.stdout)
        if auth.get("unavailable"):
            result = {"status": "no_matching_connection"}
        else:
            client = NotionClient(auth["token"])
            # Direct source API reference, bound to the configured root page only.
            response = requests.get(
                f"https://api.notion.com/v1/blocks/{auth['page_id']}/children",
                headers=client._create_headers(),
                params={"page_size": 100},
                timeout=30,
            )
            result = {"status": "probed", "root_blocks_http": response.status_code}
            if response.ok:
                root = response.json()
                result["root_first_page_blocks"] = len(root.get("results", []))
                result["root_has_more"] = root.get("has_more")
                result["root_nested_blocks"] = sum(
                    bool(b.get("has_children")) for b in root.get("results", [])
                )
            try:
                # Native resource: one yielded batch, no connector modification.
                resource = notion_pages(
                    page_ids=[auth["page_id"]], api_key=auth["token"]
                ).add_limit(1)
                pipeline = dlt.pipeline(
                    pipeline_name="notion_live_bounded",
                    pipelines_dir=str(args.output / "notion_state"),
                    destination=dlt.destinations.duckdb(
                        credentials=str(args.output / "notion_live.duckdb")
                    ),
                    dataset_name="poc",
                )
                info = pipeline.run(resource)
                result["pipeline_failed_jobs"] = info.has_failed_jobs
                if "notion_pages" in pipeline.default_schema.tables:
                    with (
                        pipeline.sql_client() as sql,
                        sql.execute_query("select id from notion_pages") as cursor,
                    ):
                        ids = {r[0] for r in cursor.fetchall()}
                    result["loaded_blocks"] = len(ids)
                    result["first_page_ids_match_direct_api"] = response.ok and ids == {
                        r["id"] for r in root.get("results", [])
                    }
                    nested = (
                        next(
                            (
                                b
                                for b in root.get("results", [])
                                if b.get("has_children")
                            ),
                            None,
                        )
                        if response.ok
                        else None
                    )
                    if nested:
                        children = client.fetch_resource(
                            "blocks", nested["id"], "children"
                        )
                        child_ids = {b["id"] for b in children.get("results", [])}
                        result["sample_nested_children"] = len(child_ids)
                        result["sample_nested_children_missing_from_connector"] = len(
                            child_ids - ids
                        )
                else:
                    result["loaded_blocks"] = 0
            except Exception as exc:  # noqa: BLE001 - report sanitized probe failures
                # Exception text can contain URLs/content; retain only types and HTTP code.
                result["connector_error_type"] = type(exc).__name__
                chain = exc
                for _ in range(8):
                    r = getattr(chain, "response", None)
                    if r is not None:
                        result["connector_http_status"] = r.status_code
                    chain = chain.__cause__ or chain.__context__
                    if chain is None:
                        break
            try:
                databases = list(
                    itertools.islice(
                        client.search(
                            filter_criteria={"value": "database", "property": "object"}
                        ),
                        1,
                    )
                )
                result["accessible_database_found"] = bool(databases)
                if databases:
                    database = databases[0]
                    pipeline = dlt.pipeline(
                        pipeline_name="notion_live_database",
                        pipelines_dir=str(args.output / "notion_state"),
                        destination=dlt.destinations.duckdb(
                            credentials=str(args.output / "notion_database_live.duckdb")
                        ),
                        dataset_name="poc",
                    )
                    source = notion_databases(
                        database_ids=[
                            {"id": database["id"], "use_name": "sample_database"}
                        ],
                        api_key=auth["token"],
                    )
                    source.resources["sample_database"].add_limit(1)
                    info = pipeline.run(source)
                    result["database_pipeline_failed_jobs"] = info.has_failed_jobs
            except Exception as exc:  # noqa: BLE001 - report sanitized probe failures
                result["database_error_type"] = type(exc).__name__
    (args.output / "live-notion-results.json").write_text(
        json.dumps(result, indent=2) + "\n"
    )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
