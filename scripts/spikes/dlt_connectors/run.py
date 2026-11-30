"""Read-only connector spike. Upstream code is imported unchanged from a pinned clone.

Synthetic HTTP fixtures exercise actual connectors and DuckDB loads, not live SaaS.
Live GitHub is read-only and uses gh credentials in memory. Results stay outside git.
"""

import argparse
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PIN = "77333016a2037bc9a95d54942cdf46ed2a117133"
STATE = {"phase": 1, "requests": []}
T1 = "2026-11-01T10:00:00.000+0000"
T2 = "2026-11-02T10:00:00.000+0000"


def block(i, nested=False):
    return {
        "object": "block",
        "id": i,
        "type": "paragraph",
        "has_children": nested,
        "parent": {"type": "page_id", "page_id": "page-1"},
        "paragraph": {
            "rich_text": [{"type": "text", "plain_text": i, "text": {"content": i}}]
        },
        "created_time": "2026-11-01T10:00:00Z",
        "last_edited_time": "2026-11-01T10:00:00Z",
    }


def notion_row(i):
    return {
        "object": "page",
        "id": i,
        "url": f"https://notion.example/{i}",
        "created_time": "2026-11-01T10:00:00Z",
        "last_edited_time": "2026-11-02T10:00:00Z",
        "properties": {"Name": {"type": "title", "title": [{"plain_text": i}]}},
        "archived": False,
    }


def jira_issue(i):
    return {
        "id": str(i),
        "key": f"POC-{i}",
        "fields": {
            "summary": "Decoder experiment",
            "description": "Try three decoders",
            "created": T1,
            "updated": T2 if STATE["phase"] > 1 else T1,
            "status": {
                "id": "2" if STATE["phase"] > 1 else "1",
                "name": "Done" if STATE["phase"] > 1 else "Open",
            },
            "issuelinks": [{"id": "link-1", "outwardIssue": {"key": "POC-2"}}],
        },
    }


def comment(i):
    return {"id": str(i), "body": f"comment-{i}", "created": T1, "updated": T1}


def history(i):
    return {
        "id": str(i),
        "created": T1 if i == 1 else T2,
        "items": [
            {
                "field": "status",
                "fromString": "Open",
                "toString": "In Progress" if i == 1 else "Done",
            }
        ],
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.handle_api()

    def do_POST(self):
        self.handle_api()

    def handle_api(self):
        url = urlparse(self.path)
        path = url.path.rstrip("/")
        query = parse_qs(url.query)
        body = json.loads(
            self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}"
        )
        STATE["requests"].append(
            {"method": self.command, "path": path, "query": query, "body": body}
        )
        data = None
        if path == "/repos/synthetic/project/events":
            data = [
                {
                    "id": str(i),
                    "type": "IssuesEvent",
                    "created_at": "2026-11-01T10:00:00Z"
                    if i < 3
                    else "2026-11-02T10:00:00Z",
                    "payload": {"action": "opened"},
                }
                for i in ([2, 1] if STATE["phase"] == 1 else [3, 2, 1])
            ]
        elif path == "/graphql":
            comments = [
                {
                    "id": f"comment-{i}",
                    "body": f"discussion-{i}",
                    "createdAt": "2026-11-01T10:00:00Z",
                    "reactionGroups": [],
                }
                for i in range(100)
            ]
            node = {
                "number": 1,
                "title": "Decoder experiment",
                "state": "MERGED",
                "createdAt": "2026-11-01T10:00:00Z",
                "updatedAt": "2026-11-02T10:00:00Z",
                "comments": {"totalCount": 101, "nodes": comments},
                "reactions": {"totalCount": 0, "nodes": []},
            }
            data = {
                "data": {
                    "repository": {
                        "pullRequests": {
                            "nodes": [node],
                            "pageInfo": {"endCursor": "end"},
                        }
                    },
                    "rateLimit": {"cost": 1, "remaining": 99},
                }
            }
        elif path == "/v1/search":
            kind = body.get("filter", {}).get("value")
            data = {
                "results": [{"id": "page-1", "object": "page"}]
                if kind == "page"
                else [],
                "next_cursor": None,
                "has_more": False,
            }
        elif path == "/v1/blocks/page-1/children":
            if "start_cursor" in query:
                data = {
                    "results": [block("block-2")],
                    "has_more": False,
                    "next_cursor": None,
                }
            else:
                data = {
                    "results": [block("block-1", True)],
                    "has_more": True,
                    "next_cursor": "second",
                }
        elif path == "/v1/blocks/block-1/children":
            data = {
                "results": [block("nested-1")],
                "has_more": False,
                "next_cursor": None,
            }
        elif path == "/v1/databases/db-1/query":
            ids = ["row-1", "row-2"] if STATE["phase"] == 1 else ["row-2"]
            index = int(body.get("start_cursor", "0"))
            data = {
                "results": [notion_row(ids[index])],
                "has_more": index + 1 < len(ids),
                "next_cursor": str(index + 1) if index + 1 < len(ids) else None,
            }
        elif path == "/rest/api/2/field":
            types = {
                "summary": "string",
                "description": "string",
                "created": "datetime",
                "updated": "datetime",
                "status": "status",
                "issuelinks": "array",
            }
            data = [
                {
                    "id": k,
                    "name": k,
                    "clauseNames": [k],
                    "custom": False,
                    "schema": {
                        "type": v,
                        **({"items": "issuelinks"} if k == "issuelinks" else {}),
                    },
                }
                for k, v in types.items()
            ]
        elif path == "/rest/api/2/myself":
            data = {"timeZone": "UTC"}
        elif path == "/rest/api/2/search/jql":
            ids = ["1", "2"] if STATE["phase"] < 3 else ["2"]
            index = int(query.get("nextPageToken", ["0"])[0])
            data = {"issues": [{"id": ids[index]}], "isLast": index + 1 == len(ids)}
            if index + 1 < len(ids):
                data["nextPageToken"] = str(index + 1)
        elif path == "/rest/api/2/issue/bulkfetch":
            issues = []
            for i in body["issueIdsOrKeys"]:
                issue = jira_issue(i)
                if "comment" in body["fields"]:
                    comments = (
                        [comment(1), comment(2)]
                        if STATE["phase"] == 1
                        else [comment(2)]
                    )
                    issue["fields"]["comment"] = {
                        "comments": [
                            {**c, "id": f"{i}-{c['id']}"} for c in comments[-1:]
                        ],
                        "total": len(comments),
                        "startAt": len(comments) - 1,
                    }
                issue["fields"] = {
                    k: v for k, v in issue["fields"].items() if k in body["fields"]
                }
                issues.append(issue)
            data = {"issues": issues, "issueErrors": []}
        elif re.fullmatch(r"/rest/api/2/issue/\d+/comment", path):
            start = int(query.get("startAt", ["0"])[0])
            issue_id = path.split("/")[-2]
            data = {
                "comments": [{**comment(start + 1), "id": f"{issue_id}-{start + 1}"}],
                "total": 2,
                "startAt": start,
                "maxResults": 1,
            }
        elif path == "/rest/api/2/changelog/bulkfetch":
            offset = int(body.get("nextPageToken", "0"))
            pairs = [
                (i, h)
                for i in body["issueIdsOrKeys"]
                for h in ([1] if STATE["phase"] == 1 else [1, 2])
            ]
            i, h = pairs[offset]
            data = {
                "issueChangeLogs": [
                    {
                        "issueId": i,
                        "changeHistories": [{**history(h), "id": f"{i}-{h}"}],
                    }
                ]
            }
            if offset + 1 < len(pairs):
                data["nextPageToken"] = str(offset + 1)
        status = 200 if data is not None else 404
        raw = json.dumps(
            data if data is not None else {"error": "unimplemented fixture endpoint"}
        ).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("x-ratelimit-remaining", "100")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def load(pipeline, source):
    info = pipeline.run(source)
    assert not info.has_failed_jobs


def rows(pipeline, table):
    with (
        pipeline.sql_client() as client,
        client.execute_query(f'SELECT * FROM "{table}"') as cursor,
    ):
        names = [col[0] for col in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live-github", action="store_true")
    args = parser.parse_args()
    actual = subprocess.check_output(
        ["git", "-C", str(args.sources), "rev-parse", "HEAD"], text=True
    ).strip()
    assert actual == PIN, actual
    args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    os.umask(0o077)
    os.environ["RUNTIME__DLTHUB_TELEMETRY"] = "false"
    sys.path.insert(0, str(args.sources / "sources"))
    import dlt
    import github
    import github.helpers as github_helpers
    import jira
    import notion
    import notion.helpers.client as notion_client
    from jira.helpers.client import JiraClient

    result = {
        "dlt_version": dlt.__version__,
        "verified_sources_sha": actual,
        "checks": [],
    }

    def check(name, observed, expected, gap=False):
        passed = observed == expected
        result["checks"].append(
            {
                "name": name,
                "observed": observed,
                "expected": expected,
                "assertion_passed": passed,
                "known_gap": gap,
            }
        )
        print(f"{'PASS' if passed else 'FAIL'} {name}: {observed}", flush=True)

    def pipeline(name):
        return dlt.pipeline(
            pipeline_name=name,
            pipelines_dir=str(args.output / "state"),
            destination=dlt.destinations.duckdb(
                credentials=str(args.output / f"{name}.duckdb")
            ),
            dataset_name="poc",
        )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    original_jira_init = JiraClient.__init__
    original_notion_url = notion_client.API_URL
    original_graphql_url = github_helpers.GRAPHQL_API_BASE_URL
    original_rest_url = github_helpers.REST_API_BASE_URL

    def local_jira(self, *a, **kw):
        original_jira_init(self, *a, **kw)
        self.base_url = base + "/"

    JiraClient.__init__ = local_jira
    notion_client.API_URL = base + "/v1"
    try:
        github_helpers.GRAPHQL_API_BASE_URL = base + "/graphql"
        gfixture = list(
            github.github_reactions(
                "synthetic", "project", access_token="synthetic", max_items=1
            ).with_resources("pull_requests")
        )
        check(
            "github.fixture_comment_count_declared",
            gfixture[0]["comments_totalCount"],
            101,
        )
        check(
            "github.fixture_comment_count_returned", len(gfixture[0]["comments"]), 100
        )
        check(
            "github.nested_comment_pagination_missing",
            len(gfixture[0]["comments"]) < gfixture[0]["comments_totalCount"],
            True,
            gap=True,
        )
        github_helpers.REST_API_BASE_URL = base
        events = pipeline("github_fixture_events")
        load(events, github.github_repo_events("synthetic", "project"))
        check("github.events_initial_rows", len(rows(events, "issues_event")), 2)
        STATE["phase"] = 2
        load(events, github.github_repo_events("synthetic", "project"))
        check(
            "github.events_incremental_new_event", len(rows(events, "issues_event")), 3
        )
        load(events, github.github_repo_events("synthetic", "project"))
        check(
            "github.events_incremental_unchanged_no_duplicates",
            len(rows(events, "issues_event")),
            3,
        )
        STATE["phase"] = 1
        pages = list(notion.notion_pages(api_key="synthetic"))
        check("notion.page_blocks_first_page", [b["id"] for b in pages], ["block-1"])
        check(
            "notion.missing_paginated_block",
            "block-2" in {b["id"] for b in pages},
            False,
            gap=True,
        )
        check(
            "notion.missing_nested_block",
            "nested-1" in {b["id"] for b in pages},
            False,
            gap=True,
        )
        np = pipeline("notion_database")
        load(
            np,
            notion.notion_databases(
                database_ids=[{"id": "db-1", "use_name": "decisions"}],
                api_key="synthetic",
            ),
        )
        check(
            "notion.database_pagination",
            sorted(r["id"] for r in rows(np, "decisions")),
            ["row-1", "row-2"],
        )
        STATE["phase"] = 2
        load(
            np,
            notion.notion_databases(
                database_ids=[{"id": "db-1", "use_name": "decisions"}],
                api_key="synthetic",
            ),
        )
        check(
            "notion.replace_removes_absent_row",
            [r["id"] for r in rows(np, "decisions")],
            ["row-2"],
        )
        check(
            "notion.no_history_in_replaced_table",
            len(rows(np, "decisions")),
            1,
            gap=True,
        )
        STATE["phase"] = 1
        jp = pipeline("jira_memory")
        credentials = {
            "subdomain": "synthetic",
            "email": "poc@example.invalid",
            "api_token": "synthetic",
        }

        def jira_source(**kw):
            return jira.jira(**credentials, **kw).with_resources(
                "issues", "issue_comments", "issue_changelogs"
            )

        load(jp, jira_source())
        check("jira.issues_pagination", len(rows(jp, "issues")), 2)
        check("jira.comments_pagination", len(rows(jp, "issue_comments")), 4)
        check("jira.changelog_pagination", len(rows(jp, "issue_changelogs")), 2)
        check(
            "jira.links_absent_by_default",
            "issues__issuelinks" in jp.default_schema.tables,
            False,
            gap=True,
        )
        STATE["phase"] = 2
        load(jp, jira_source(excluded_columns=[]))
        check("jira.update_merge_no_duplicate_issues", len(rows(jp, "issues")), 2)
        check(
            "jira.status_updated",
            sorted({r["status__name"] for r in rows(jp, "issues")}),
            ["Done"],
        )
        check("jira.deleted_comment_removed", len(rows(jp, "issue_comments")), 2)
        check("jira.history_preserved", len(rows(jp, "issue_changelogs")), 4)
        check(
            "jira.links_explicitly_enabled",
            "issues__issuelinks" in jp.default_schema.tables,
            True,
        )
        load(jp, jira_source(excluded_columns=[]))
        check("jira.unchanged_reload_no_duplicates", len(rows(jp, "issues")), 2)
        STATE["phase"] = 3
        load(jp, jira_source(excluded_columns=[]))
        check("jira.deleted_issue_still_present", len(rows(jp, "issues")), 2, gap=True)
        result["fixture_requests"] = copy.deepcopy(STATE["requests"])
    finally:
        JiraClient.__init__ = original_jira_init
        notion_client.API_URL = original_notion_url
        github_helpers.GRAPHQL_API_BASE_URL = original_graphql_url
        github_helpers.REST_API_BASE_URL = original_rest_url
        server.shutdown()
        server.server_close()
    if args.live_github:
        token = subprocess.check_output(["gh", "auth", "token"], text=True).strip()
        gp = pipeline("github_live")
        for iteration in range(2):
            start = time.monotonic()
            load(
                gp,
                github.github_reactions(
                    "felipemeriga",
                    "kioku",
                    access_token=token,
                    items_per_page=2,
                    max_items=4,
                ).with_resources("pull_requests"),
            )
            records = rows(gp, "pull_requests")
            check(f"github.live_run_{iteration + 1}_rows", len(records), 4)
            result.setdefault("live", []).append(
                {
                    "connector": "github",
                    "run": iteration + 1,
                    "seconds": round(time.monotonic() - start, 3),
                    "rows": len(records),
                }
            )
        expected = json.loads(
            subprocess.check_output(
                [
                    "gh",
                    "api",
                    "repos/felipemeriga/kioku/pulls?state=all&sort=created&direction=desc&per_page=4",
                ],
                text=True,
            )
        )
        by_number = {r["number"]: r for r in records}
        check(
            "github.live_ids_match_rest",
            sorted(by_number),
            sorted(r["number"] for r in expected),
        )
        check(
            "github.live_titles_match_rest",
            all(by_number[r["number"]]["title"] == r["title"] for r in expected),
            True,
        )
        check(
            "github.live_updated_dates_match_rest",
            all(
                by_number[r["number"]]["updated_at"].isoformat().replace("+00:00", "Z")
                == r["updated_at"]
                for r in expected
            ),
            True,
        )
        check(
            "github.merged_timestamp_missing",
            "merged_at" in records[0],
            False,
            gap=True,
        )
        check(
            "github.head_base_branches_missing",
            "head_ref_name" in records[0],
            False,
            gap=True,
        )
        result["github_pr_numbers"] = sorted(by_number)
        result["github_record_fields"] = sorted(records[0])
        result["github_reference_sha256"] = hashlib.sha256(
            json.dumps(expected, sort_keys=True).encode()
        ).hexdigest()
    (args.output / "results.json").write_text(
        json.dumps(result, indent=2, default=str) + "\n"
    )
    failed = [c["name"] for c in result["checks"] if not c["assertion_passed"]]
    print(
        json.dumps(
            {
                "checks": len(result["checks"]),
                "failed": failed,
                "output": str(args.output),
            }
        )
    )
    return bool(failed)


if __name__ == "__main__":
    raise SystemExit(main())
