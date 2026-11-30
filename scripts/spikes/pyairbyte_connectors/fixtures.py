"""Local HTTP fixtures for unmodified connector logic and real PyAirbyte DuckDB caches.

Only Jira/Notion API base URLs are redirected. GitHub uses its native api_url option.
These simulate the provider APIs; they are not Jira/Notion installations.
"""

import argparse
import copy
import json
import os
import re
import shutil
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

os.environ["DO_NOT_TRACK"] = "1"
os.environ["AIRBYTE_ENABLE_UNSAFE_CODE"] = "true"
STATE = {
    "phase": 1,
    "provider": "",
    "requests": [],
    "unhandled": [],
    "state_inputs": [],
}
T1 = "2026-11-01T10:00:00.000Z"
T2 = "2026-11-02T10:00:00.000Z"


def stamp():
    return T1 if STATE["phase"] == 1 else T2


def block(i, nested=False):
    return {
        "object": "block",
        "id": i,
        "type": "paragraph",
        "has_children": nested,
        "created_time": T1,
        "last_edited_time": stamp(),
        "archived": False,
        "parent": {"type": "page_id", "page_id": "page-1"},
        "paragraph": {
            "rich_text": [
                {
                    "type": "text",
                    "text": {"content": i + (" edited" if STATE["phase"] > 1 else "")},
                    "plain_text": i,
                }
            ]
        },
    }


def page(i):
    return {
        "object": "page",
        "id": i,
        "created_time": T1,
        "last_edited_time": stamp(),
        "archived": False,
        "parent": {"type": "workspace", "workspace": True},
        "properties": {"title": {"type": "title", "title": [{"plain_text": i}]}},
    }


def issue(i):
    return {
        "id": str(i),
        "key": f"POC-{i}",
        "fields": {
            "summary": "Decoder trial",
            "description": {
                "type": "doc",
                "version": 1,
                "content": [
                    {
                        "type": "paragraph",
                        "content": [{"type": "text", "text": "Try three decoders"}],
                    }
                ],
            },
            "created": T1,
            "updated": stamp(),
            "status": {
                "id": "2" if STATE["phase"] > 1 else "1",
                "name": "Done" if STATE["phase"] > 1 else "Open",
            },
            "project": {"id": "poc", "key": "POC"},
            "issuelinks": [{"id": "link-1", "outwardIssue": {"key": "POC-2"}}],
        },
    }


def pull(i):
    return {
        "id": i,
        "number": i,
        "title": "Decoder trial",
        "body": "Trial report",
        "created_at": T1,
        "updated_at": stamp(),
        "state": "closed" if STATE["phase"] > 1 else "open",
        "merged_at": T2 if STATE["phase"] > 1 else None,
        "head": {"ref": "decoder-trial", "sha": "abc", "repo": {"id": 1}},
        "base": {"ref": "main", "sha": "def", "repo": {"id": 1}},
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.handle_api()

    def do_POST(self):
        self.handle_api()

    def handle_api(self):
        parsed = urlparse(self.path)
        path, query = parsed.path.rstrip("/"), parse_qs(parsed.query)
        body = json.loads(
            self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}"
        )
        STATE["requests"].append(
            {
                "provider": STATE["provider"],
                "phase": STATE["phase"],
                "method": self.command,
                "path": path,
                "query": query,
                "body": body,
            }
        )
        data, status, extra = None, 200, {}
        if path == "/rate_limit":
            data = {
                "resources": {
                    "core": {"limit": 5000, "remaining": 4999, "reset": 2000000000},
                    "graphql": {"limit": 5000, "remaining": 4999, "reset": 2000000000},
                },
                "rate": {"limit": 5000, "remaining": 4999, "reset": 2000000000},
            }
        elif path == "/rest/api/3/search/jql":
            if STATE["phase"] == 400:
                data, status = {"errorMessages": ["Project access denied"]}, 400
            else:
                ids = [1, 2] if STATE["phase"] < 3 else [2]
                offset = int(query.get("nextPageToken", ["0"])[0])
                data = {
                    "issues": [issue(ids[offset])],
                    "isLast": offset + 1 == len(ids),
                }
                if offset + 1 < len(ids):
                    data["nextPageToken"] = str(offset + 1)
        elif re.fullmatch(r"/rest/api/3/issue/\d+/(comment|changelog)", path):
            i, kind = path.split("/")[-2:]
            offset = int(query.get("startAt", ["0"])[0])
            if kind == "comment":
                ids = [1, 2] if STATE["phase"] == 1 else [2]
                records = [
                    {
                        "id": f"{i}-{n}",
                        "body": {"type": "doc", "version": 1, "content": []},
                        "created": T1,
                        "updated": stamp(),
                    }
                    for n in ids
                ]
                field = "comments"
            else:
                ids = [1] if STATE["phase"] == 1 else [1, 2]
                records = [
                    {
                        "id": f"{i}-{n}",
                        "created": T1 if n == 1 else T2,
                        "items": [
                            {
                                "field": "status",
                                "fromString": "Open",
                                "toString": "In Progress" if n == 1 else "Done",
                            }
                        ],
                    }
                    for n in ids
                ]
                field = "values"
            data = {
                field: records[offset : offset + 1],
                "startAt": offset,
                "maxResults": 1,
                "total": len(records),
            }
        elif path == "/v1/search":
            offset = int(body.get("start_cursor", "0"))
            data = {
                "results": [page(f"page-{offset + 1}")],
                "has_more": offset == 0,
                "next_cursor": "1" if offset == 0 else None,
            }
        elif path == "/v1/blocks/page-1/children":
            if STATE["phase"] > 1:
                data = {
                    "results": [block("block-a", True)],
                    "has_more": False,
                    "next_cursor": None,
                }
            elif "start_cursor" in query:
                data = {
                    "results": [block("block-b")],
                    "has_more": False,
                    "next_cursor": None,
                }
            else:
                data = {
                    "results": [block("block-a", True)],
                    "has_more": True,
                    "next_cursor": "1",
                }
        elif path == "/v1/blocks/block-a/children":
            data = {
                "results": [block("nested-1")],
                "has_more": False,
                "next_cursor": None,
            }
        elif path == "/v1/blocks/page-2/children":
            data = {
                "results": [block("block-c")],
                "has_more": False,
                "next_cursor": None,
            }
        elif path == "/repos/synthetic/project":
            data = {
                "id": 1,
                "name": "project",
                "full_name": "synthetic/project",
                "default_branch": "main",
                "owner": {"login": "synthetic"},
            }
        elif path == "/repos/synthetic/project/pulls":
            offset = int(query.get("page", ["1"])[0]) - 1
            ids = [2, 1] if STATE["phase"] == 1 else [3, 2, 1]
            data = [pull(ids[offset])] if offset < len(ids) else []
            if offset + 1 < len(ids):
                extra["Link"] = (
                    f'<http://127.0.0.1:{self.server.server_port}{path}?page={offset + 2}&per_page=1>; rel="next"'
                )
        elif path == "/repos/synthetic/project/issues/comments":
            page_number = int(query.get("page", ["1"])[0])
            ids = range(1, 101) if page_number == 1 else range(101, 102)
            data = [
                {
                    "id": i,
                    "body": f"discussion-{i}",
                    "created_at": T1,
                    "updated_at": stamp(),
                    "issue_url": "https://api.github.com/repos/synthetic/project/issues/1",
                    "html_url": f"https://github.com/synthetic/project/issues/1#issuecomment-{i}",
                }
                for i in ids
            ]
            if page_number == 1:
                extra["Link"] = (
                    f'<http://127.0.0.1:{self.server.server_port}{path}?page=2&per_page=100>; rel="next"'
                )
        if data is None:
            STATE["unhandled"].append(path)
            data, status = {"errorMessages": ["Unimplemented fixture endpoint"]}, 400
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("x-ratelimit-remaining", "1000")
        for key, value in extra.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--manifests", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    os.umask(0o077)
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    runtime = args.output / "runtime"
    runtime.mkdir(exist_ok=True, mode=0o700)
    os.environ["AIRBYTE_TEMP_DIR"] = str(runtime)
    import airbyte
    import yaml
    from airbyte.caches import DuckDBCache

    result = {"checks": [], "runs": []}

    def check(name, observed, expected, gap=False):
        result["checks"].append(
            {
                "name": name,
                "observed": observed,
                "expected": expected,
                "passed": observed == expected,
                "known_gap": gap,
            }
        )
        print(json.dumps(result["checks"][-1]), flush=True)
        (args.output / "fixture-results.json").write_text(
            json.dumps(result, indent=2, default=str)
        )

    def observe_state(source):
        executor = source.executor
        original = executor.execute

        def traced(arguments, **kwargs):
            if "--state" in arguments:
                path = Path(arguments[arguments.index("--state") + 1])
                STATE["state_inputs"].append(
                    {
                        "provider": STATE["provider"],
                        "phase": STATE["phase"],
                        "state": json.loads(path.read_text()),
                    }
                )
            return original(arguments, **kwargs)

        executor.execute = traced
        return source

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    configs = {
        "jira": {
            "credentials": {
                "auth_type": "API Token",
                "email": "poc@example.invalid",
                "api_token": "synthetic",
            },
            "domain": "synthetic.atlassian.net",
            "start_date": "2026-11-01T00:00:00Z",
            "num_workers": 1,
        },
        "notion": {
            "credentials": {"auth_type": "token", "token": "synthetic"},
            "start_date": "2026-11-01T00:00:00.000Z",
            "num_workers": 1,
        },
        "github": {
            "credentials": {
                "option_title": "PAT Credentials",
                "personal_access_token": "synthetic",
            },
            "repositories": ["synthetic/project"],
            "api_url": base,
            "start_date": "2026-11-01T00:00:00Z",
            "num_workers": 1,
        },
    }
    streams = {
        "jira": ["issues", "issue_comments", "issue_changelogs"],
        "notion": ["pages", "blocks"],
        "github": ["pull_requests", "comments"],
    }
    sources = {}
    caches = {}
    try:
        for name, config in configs.items():
            STATE["provider"], STATE["phase"] = name, 1
            directory = args.output / "fixture-manifests" / name
            directory.mkdir(parents=True, exist_ok=True)
            manifest = yaml.safe_load(
                (args.manifests / name / "manifest.yaml").read_text()
            )
            changes = []
            if name != "github":

                def redirect(node, path="", provider=name, change_list=changes):
                    if isinstance(node, dict):
                        for key, value in node.items():
                            if key == "url_base" and isinstance(value, str):
                                new = base + (
                                    "/v1/" if provider == "notion" else "/rest/api/3/"
                                )
                                change_list.append(
                                    {
                                        "path": path + "/" + key,
                                        "before": value,
                                        "after": new,
                                    }
                                )
                                node[key] = new
                            else:
                                redirect(value, path + "/" + key)
                    elif isinstance(node, list):
                        for index, value in enumerate(node):
                            redirect(value, path + f"/{index}")

                redirect(manifest)
            (directory / "manifest.yaml").write_text(
                yaml.safe_dump(manifest, sort_keys=False)
            )
            (directory / "changes.json").write_text(json.dumps(changes, indent=2))
            shutil.copy2(
                args.manifests / name / "components.py", directory / "components.py"
            )
            source = sources[name] = airbyte.get_source(
                f"source-{name}",
                config=config,
                source_manifest=directory / "manifest.yaml",
                streams=streams[name],
            )
            cache = caches[name] = DuckDBCache(
                db_path=args.output / f"{name}.duckdb",
                cache_dir=args.output / "cache" / name,
            )
            observe_state(source)
            first = source.read(cache=cache)
            snapshot = {s: list(first[s]) for s in streams[name]}
            result["runs"].append(
                {
                    "provider": name,
                    "phase": 1,
                    "counts": {s: len(v) for s, v in snapshot.items()},
                }
            )
            if name == "jira":
                check("jira.paginated_issues", len(snapshot["issues"]), 2)
                check("jira.paginated_comments", len(snapshot["issue_comments"]), 4)
                check("jira.paginated_changelogs", len(snapshot["issue_changelogs"]), 2)
                check(
                    "jira.links_preserved_by_default",
                    bool(snapshot["issues"][0]["fields"].get("issuelinks")),
                    True,
                )
                check(
                    "jira.rich_text_preserved",
                    snapshot["issues"][0]["fields"]["description"]["type"],
                    "doc",
                )
            elif name == "notion":
                check("notion.search_pagination", len(snapshot["pages"]), 2)
                check(
                    "notion.recursion_and_block_pagination",
                    sorted(r["id"] for r in snapshot["blocks"]),
                    ["block-a", "block-b", "block-c", "nested-1"],
                )
                check(
                    "notion.parent_preserved",
                    all(r.get("parent") for r in snapshot["blocks"]),
                    True,
                )
            else:
                check("github.pr_pagination", len(snapshot["pull_requests"]), 2)
                check("github.more_than_100_comments", len(snapshot["comments"]), 101)
                check(
                    "github.branches_preserved",
                    all(r["base"]["ref"] == "main" for r in snapshot["pull_requests"]),
                    True,
                )
            STATE["phase"] = 2
            second = source.read(cache=cache)
            snapshot = {s: list(second[s]) for s in streams[name]}
            result["runs"].append(
                {
                    "provider": name,
                    "phase": 2,
                    "counts": {s: len(v) for s, v in snapshot.items()},
                }
            )
            if name == "jira":
                check("jira.update_no_duplicates", len(snapshot["issues"]), 2)
                check(
                    "jira.status_updated",
                    sorted({r["fields"]["status"]["name"] for r in snapshot["issues"]}),
                    ["Done"],
                )
                check("jira.history_preserved", len(snapshot["issue_changelogs"]), 4)
                check(
                    "jira.deleted_comment_remains_in_merge_cache",
                    len(snapshot["issue_comments"]),
                    4,
                    gap=True,
                )
            elif name == "notion":
                check("notion.update_no_duplicate_blocks", len(snapshot["blocks"]), 4)
                check(
                    "notion.deleted_block_remains_in_merge_cache",
                    "block-b" in {r["id"] for r in snapshot["blocks"]},
                    True,
                    gap=True,
                )
                changed = next(r for r in snapshot["blocks"] if r["id"] == "block-a")
                check(
                    "notion.updated_content",
                    changed["paragraph"]["rich_text"][0]["text"]["content"],
                    "block-a edited",
                )
            else:
                check("github.new_pr_and_update", len(snapshot["pull_requests"]), 3)
                check(
                    "github.merge_timestamp_updated",
                    all(
                        r["merged_at"]
                        == datetime.fromisoformat(T2).replace(tzinfo=None)
                        for r in snapshot["pull_requests"]
                    ),
                    True,
                )
            source = sources[name] = airbyte.get_source(
                f"source-{name}",
                config=config,
                source_manifest=directory / "manifest.yaml",
                streams=streams[name],
            )
            cache = caches[name] = DuckDBCache(
                db_path=args.output / f"{name}.duckdb",
                cache_dir=args.output / "cache" / name,
            )
            observe_state(source)
            third = source.read(cache=cache)
            check(
                f"{name}.unchanged_reload_no_duplicates",
                {s: len(list(third[s])) for s in streams[name]},
                {s: len(v) for s, v in snapshot.items()},
            )
        jira_queries = {
            phase: [
                r["query"].get("jql", [""])[0]
                for r in STATE["requests"]
                if r["provider"] == "jira"
                and r["phase"] == phase
                and r["path"].endswith("search/jql")
            ]
            for phase in [1, 2]
        }
        check(
            "jira.incremental_cursor_advances",
            jira_queries[1][0] != jira_queries[2][0],
            True,
        )
        STATE["provider"], STATE["phase"] = "jira", 3
        third = sources["jira"].read(cache=caches["jira"])
        check(
            "jira.deleted_issue_remains_in_merge_cache",
            len(list(third["issues"])),
            2,
            gap=True,
        )
        STATE["phase"] = 400
        silent = list(sources["jira"].get_records("issues"))
        check("jira.http400_ignored_not_failed", len(silent), 0, gap=True)
        check("fixtures.no_unhandled_requests", STATE["unhandled"], [])
    finally:
        result["requests"] = copy.deepcopy(STATE["requests"])
        result["state_inputs"] = copy.deepcopy(STATE["state_inputs"])
        (args.output / "fixture-results.json").write_text(
            json.dumps(result, indent=2, default=str)
        )
        server.shutdown()
        server.server_close()
    failures = [c["name"] for c in result["checks"] if not c["passed"]]
    print(
        json.dumps({"checks": len(result["checks"]), "failures": failures}), flush=True
    )
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
