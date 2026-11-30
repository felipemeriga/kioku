"""Temporal authority and original evidence expansion, not just mocked search ranking."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from services.agent_memory import (
    bounds,
    encode_reference,
    folders_in_scope,
    journal_activity,
    lexical_terms,
    read_memory,
    search_memory,
)
from services.agent_memory_index import chunks_for_event

OWNER = "11111111-1111-4111-8111-111111111111"
ROOT = "22222222-2222-4222-8222-222222222220"
FOLDER = "22222222-2222-4222-8222-222222222222"
SIBLING = "22222222-2222-4222-8222-222222222223"
SESSION = "33333333-3333-4333-8333-333333333333"


class Query:
    def __init__(self, rows):
        self.rows = list(rows)
        self.one = False
        self.maximum = None
        self.offset = 0
        self.ordering = []

    def select(self, *_):
        return self

    def eq(self, k, v):
        self.rows = [r for r in self.rows if r.get(k) == v]
        return self

    def in_(self, k, v):
        self.rows = [r for r in self.rows if r.get(k) in v]
        return self

    def gte(self, k, v):
        self.rows = [r for r in self.rows if r.get(k) is not None and r[k] >= v]
        return self

    def lt(self, k, v):
        self.rows = [r for r in self.rows if r.get(k) is not None and r[k] < v]
        return self

    def gt(self, k, v):
        self.rows = [r for r in self.rows if r.get(k) is not None and r[k] > v]
        return self

    def order(self, k, desc=False):
        self.ordering.append((k, desc))
        return self

    def range(self, start, end):
        self.offset = start
        self.maximum = end + 1
        return self

    def limit(self, v):
        self.maximum = v
        return self

    @property
    def not_(self):
        self.negated = True
        return self

    def is_(self, key, value):
        if getattr(self, "negated", False):
            self.rows = [r for r in self.rows if r.get(key) is not None]
        else:
            self.rows = [r for r in self.rows if r.get(key) is None]
        return self

    def single(self):
        self.one = True
        return self

    def execute(self):
        for key, desc in reversed(self.ordering):
            self.rows.sort(key=lambda row: row.get(key) or "", reverse=desc)
        rows = self.rows[self.offset : self.maximum]
        return SimpleNamespace(data=rows[0] if self.one else rows)


class Database:
    def __init__(self):
        self.rows = {
            "folders": [
                {"id": ROOT, "user_id": OWNER, "name": "root", "kind": "folder", "parent_id": None},
                {"id": FOLDER, "user_id": OWNER, "name": "repo", "kind": "repo", "parent_id": ROOT},
                {
                    "id": SIBLING,
                    "user_id": OWNER,
                    "name": "sibling",
                    "kind": "repo",
                    "parent_id": ROOT,
                },
                {
                    "id": "foreign",
                    "user_id": "another-owner",
                    "name": "repo",
                    "kind": "repo",
                    "parent_id": ROOT,
                },
            ]
        }

    def table(self, name):
        return Query(self.rows.get(name, []))


def test_root_scope_can_narrow_without_expanding_authority():
    sb = Database()
    assert {r["id"] for r in folders_in_scope(sb, OWNER, [ROOT, FOLDER, SIBLING], "root")} == {
        ROOT,
        FOLDER,
        SIBLING,
    }
    assert [r["id"] for r in folders_in_scope(sb, OWNER, [ROOT, FOLDER, SIBLING], "repo")] == [
        FOLDER
    ]
    with pytest.raises(HTTPException):
        folders_in_scope(sb, OWNER, [FOLDER], "sibling")
    assert folders_in_scope(sb, OWNER, []) == []


def test_duplicate_repo_names_are_not_silently_chosen():
    sb = Database()
    sb.rows["folders"][2]["name"] = "repo"
    with pytest.raises(HTTPException) as err:
        folders_in_scope(sb, OWNER, [FOLDER, SIBLING], "repo")
    assert err.value.status_code == 404


def test_local_day_and_asof_boundaries_are_enforced():
    assert bounds("2026-11-05", "2026-11-05", tz="America/Sao_Paulo") == (
        "2026-11-05T03:00:00+00:00",
        "2026-11-06T03:00:00+00:00",
    )
    assert bounds(as_of="2026-11-05T12:00:00-03:00")[1] == "2026-11-05T15:00:00.000001+00:00"
    start, end = bounds("2026-11-01", "2026-11-01", tz="America/New_York")
    assert (
        datetime.fromisoformat(end) - datetime.fromisoformat(start)
    ).total_seconds() == 25 * 3600


@pytest.mark.parametrize(
    "kwargs",
    [
        {"from_date": "2026-02-30"},
        {"tz": "not/a/zone"},
        {"from_date": "2026-11-08", "through_date": "2026-11-01"},
        {"as_of": "2026-11-05T12:00:00"},
        {"query": "bad\ninput"},
        {"limit": True},
        {"offset": -1},
        {"queries": ["x"] * 9},
        {"session": "a%*"},
        {"order": "random"},
    ],
)
def test_invalid_inputs_fail_before_provider_search(kwargs):
    with pytest.raises(HTTPException):
        search_memory(Database(), OWNER, [FOLDER], **kwargs)


def archive(arguments="GOMEMLIMIT=3GiB"):
    sb = Database()
    records = [
        {
            "timestamp": "2026-11-05T23:00:00+00:00",
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "call_id": "pair",
                "name": "exec",
                "arguments": arguments,
            },
        },
        {
            "timestamp": "2026-11-06T04:00:00+00:00",
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "pair",
                "output": "future result",
            },
        },
    ]
    raw = b""
    events = []
    for i, record in enumerate(records, 1):
        line = (json.dumps(record) + "\n").encode()
        events.append(
            {
                "user_id": OWNER,
                "folder_id": FOLDER,
                "session_id": SESSION,
                "event_id": str(i) * 64,
                "object_id": "segment",
                "byte_offset": len(raw),
                "byte_length": len(line),
                "event_at": record["timestamp"],
                "record_sequence": i,
                "stream_id": "native",
                "generation": 1,
                "role": "tool",
                "event_type": "tool_call" if i == 1 else "tool_result",
                "displayable": True,
                "inherited": False,
                "call_id": "pair",
                "source_truncated": False,
            }
        )
        raw += line
    sb.rows["agent_evidence_sessions"] = [
        {
            "id": SESSION,
            "user_id": OWNER,
            "folder_id": FOLDER,
            "agent": "codex",
            "native_session_id": "native",
            "deleted_at": None,
        }
    ]
    sb.rows["agent_evidence_events"] = events
    sb.rows["agent_evidence_objects"] = [
        {
            "session_id": SESSION,
            "user_id": OWNER,
            "folder_id": FOLDER,
            "object_id": "segment",
            "storage_path": "private/segment",
            "sha256": hashlib.sha256(raw).hexdigest(),
            "byte_length": len(raw),
            "committed_revision": 1,
        }
    ]
    sb.storage = SimpleNamespace(from_=lambda _: SimpleNamespace(download=lambda _: raw))
    return sb


def reference():
    return encode_reference(
        {
            "v": 1,
            "owner": OWNER,
            "folder": FOLDER,
            "session": SESSION,
            "event": "1" * 64,
            "start": 0,
            "length": 17,
            "after": None,
            "before": "2026-11-06T03:00:00+00:00",
            "timezone": "America/Sao_Paulo",
        }
    )


def test_evidence_reference_keeps_cutoff_for_neighbors_and_paired_results(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-only-reference-key")
    result = read_memory(archive(), OWNER, [FOLDER], reference(), before=3, after=3)
    assert len(result["evidence"]) == 1
    assert result["evidence"][0]["excerpt"] == "exec\nGOMEMLIMIT=3GiB"
    assert result["evidence"][0]["provenance"] == "command_only"
    assert result["time_scope"]["before_exclusive"] == "2026-11-06T03:00:00+00:00"


def test_long_original_continuation_is_exact_and_retains_temporal_authority(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-only-reference-key")
    arguments = "memory measurement. " * 200
    sb = archive(arguments)
    locator = reference()
    parts = []
    while locator:
        result = read_memory(sb, OWNER, [FOLDER], locator, before=0, after=0, char_limit=1000)
        assert len(result["evidence"]) == 1
        assert result["time_scope"]["before_exclusive"] == "2026-11-06T03:00:00+00:00"
        row = result["evidence"][0]
        assert row["event_id"] == "1" * 64
        assert row["char_start"] == sum(map(len, parts))
        assert row["recorded_local"] == "2026-11-05T20:00:00-03:00"
        parts.append(row["excerpt"])
        locator = row["next_reference"]
        assert bool(locator) is row["has_more"]
    assert "".join(parts) == "exec\n" + arguments


def test_recorded_local_disambiguates_the_calendar_day():
    from services.agent_memory import recorded_local

    assert recorded_local("2026-11-05T02:02:00Z", "America/Sao_Paulo") == (
        "2026-11-04T23:02:00-03:00"
    )
    assert recorded_local(None, "UTC") is None


def test_topical_journal_navigation_uses_dated_bodies_and_readable_revision(monkeypatch):
    from services.agent_memory import journal_activity

    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-journal-reference")
    sb = Database()
    common = {
        "user_id": OWNER,
        "folder_id": FOLDER,
        "session_id": "native",
        "agent": "codex",
        "title": "Future SDK deployment",
        "summary": "SDK merged next week",
    }
    sb.rows["agent_journal_search_entries"] = [
        {
            **common,
            "entry_id": "early",
            "captured_at": "2026-11-06T12:00:00+00:00",
            "body": "Memory budget initially 3GiB. " * 300,
        },
        {
            **common,
            "entry_id": "later",
            "captured_at": "2026-11-06T19:00:00+00:00",
            "body": "Memory budget raised to 4GiB; package change merged, deployment unverified.",
        },
    ]
    result = journal_activity(sb, OWNER, [FOLDER], None, None, "UTC", terms=["memory", "budget"])
    day = result["days"][0]
    assert "4GiB" in day["summary"] and "3GiB" not in day["summary"]
    assert day["summary_char_start"] > 6000
    assert day["summary_truncated"]
    assert "next week" not in day["summary"]
    expanded = read_memory(sb, OWNER, [FOLDER], day["reference"])
    assert expanded["evidence"][0]["excerpt"].startswith("2026-11-06T19:00:00")
    assert "4GiB" in expanded["evidence"][0]["excerpt"]
    assert journal_activity(sb, OWNER, [FOLDER], None, None, "UTC", terms=["sdk"])["days"] == []


def test_short_later_identifier_update_is_not_hidden_by_verbose_earlier_report(monkeypatch):
    from services.agent_memory import journal_activity

    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-journal-reference")
    sb = Database()
    common = {
        "user_id": OWNER,
        "folder_id": FOLDER,
        "session_id": "native",
        "agent": "codex",
        "title": "Memory investigation",
    }
    sb.rows["agent_journal_search_entries"] = [
        {
            **common,
            "entry_id": "trial",
            "captured_at": "2026-11-06T12:00:00Z",
            "body": "Garbage collector memory budget experiment chose GOMEMLIMIT=3GiB.",
        },
        {
            **common,
            "entry_id": "final",
            "captured_at": "2026-11-06T17:00:00Z",
            "body": "Updated PR to GOMEMLIMIT=4GiB; running services unchanged.",
        },
        {
            **common,
            "entry_id": "unrelated",
            "captured_at": "2026-11-06T20:00:00Z",
            "body": "Memory capture upload budget retry still pending.",
        },
    ]
    activity = journal_activity(
        sb, OWNER, [FOLDER], None, None, "UTC", terms=["garbage", "collector", "memory", "budget"]
    )
    assert activity["days"][0]["summary"].startswith("2026-11-06T17:00:00Z")
    assert "4GiB" in activity["days"][0]["summary"]
    assert "upload" not in activity["days"][0]["summary"]


def test_references_are_reauthorized_and_tampering_is_rejected(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-only-reference-key")
    ref = reference()
    for user, allowed, token in [
        (OWNER, [SIBLING], ref),
        ("other", [FOLDER], ref),
        (OWNER, [FOLDER], ref[:-1] + "x"),
    ]:
        with pytest.raises(HTTPException):
            read_memory(archive(), user, allowed, token)


def test_lexical_index_contains_deep_spans_not_just_preview():
    full = "prefix " * 1000 + " rare_original_needle"
    chunks = list(
        chunks_for_event(
            {"event_id": "id", "displayable": True, "inherited": False, "_content": full}
        )
    )
    match = next(c for c in chunks if "rare_original_needle" in c["text"])
    assert match["char_start"] > 4096
    assert match["text"] == full[match["char_start"] : match["char_start"] + match["char_length"]]
    assert list(chunks_for_event({"displayable": True, "inherited": True, "_content": full})) == []


def test_api_and_native_tools_share_authorized_dispatch():
    from services.agent_memory_tools import execute_memory_tool

    with patch("services.agent_memory_tools.search_memory", return_value={"matches": []}) as search:
        execute_memory_tool(
            Database(),
            "search_agent_history",
            {"folder": "repo", "timezone": "America/Sao_Paulo"},
            OWNER,
            [FOLDER],
        )
        assert search.call_args.args[:3] == (search.call_args.args[0], OWNER, [FOLDER])
        assert search.call_args.kwargs["tz"] == "America/Sao_Paulo"
        assert search.call_args.kwargs["folder"] == "repo"
        search.reset_mock()
        result = json.loads(
            execute_memory_tool(
                Database(), "search_agent_history", {}, OWNER, [FOLDER], filename="one.md"
            )
        )
        assert result["code"] == "memory_requires_folder_scope"
        search.assert_not_called()


def test_weekly_root_activity_is_scoped_and_asof_omits_revised_summaries(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-journal-reference")
    sb = Database()
    sb.rows["agent_journal_search_entries"] = [
        {
            "user_id": OWNER,
            "folder_id": fid,
            "session_id": fid,
            "agent": "codex",
            "title": "Reported work",
            "summary": "Future session overview: deployed next week",
            "body": "Reported investigation on this day, not deployed proof",
            "captured_at": "2026-11-06T20:00:00+00:00",
            "entry_id": fid,
        }
        for fid in [FOLDER, SIBLING]
    ]
    sb.rpc = lambda name, arguments: SimpleNamespace(
        execute=lambda: SimpleNamespace(
            data={"matches": [], "total_matches": 0, "index_pending_objects": 0, "has_more": False}
        )
    )
    result = search_memory(
        sb,
        OWNER,
        [ROOT, FOLDER, SIBLING],
        from_date="2026-11-02",
        through_date="2026-11-08",
        tz="America/Sao_Paulo",
    )
    assert len(result["activity"]["days"]) == 2
    assert all(r["source_kind"] == "journal_entries" for r in result["activity"]["days"])
    assert all("next week" not in r["summary"] for r in result["activity"]["days"])
    assert all("this day" in r["summary"] for r in result["activity"]["days"])
    selected = search_memory(sb, OWNER, [FOLDER, SIBLING], session=FOLDER)
    assert len(selected["activity"]["days"]) == 1
    narrowed = search_memory(
        sb,
        OWNER,
        [ROOT, FOLDER, SIBLING],
        folder="repo",
        from_date="2026-11-02",
        through_date="2026-11-08",
    )
    assert len(narrowed["activity"]["days"]) == 1
    historical = search_memory(sb, OWNER, [ROOT, FOLDER, SIBLING], as_of="2026-11-06")
    assert historical["activity"] is None


def test_public_and_native_mcp_register_readonly_offloaded_memory_tools():
    import asyncio
    import inspect

    import mcp_server
    from services.ai.native_tools import native_mcp

    native = {tool.name: tool for tool in asyncio.run(native_mcp.list_tools())}
    public = {tool.name: tool for tool in asyncio.run(mcp_server.mcp.list_tools())}
    assert native["search_agent_history"].inputSchema["properties"]["limit"]["maximum"] == 10
    for tools in [public, native]:
        assert (
            tools["search_agent_history"].inputSchema["properties"]["evidence_mode"]["default"]
            == "cached_preview"
        )
    for tools, max_neighbors, max_chars in [(public, 3, 16000), (native, 1, 8000)]:
        properties = tools["read_agent_evidence"].inputSchema["properties"]
        for bound in ("before_records", "after_records"):
            assert properties[bound]["minimum"] == 0
            assert properties[bound]["maximum"] == max_neighbors
        assert properties["char_limit"]["minimum"] == 1000
        assert properties["char_limit"]["maximum"] == max_chars
    for name in ["search_agent_history", "read_agent_evidence"]:
        tool = mcp_server.mcp._tool_manager.get_tool(name)
        assert inspect.iscoroutinefunction(tool.fn)
        assert tool.annotations.readOnlyHint is True
        assert native[name].annotations.readOnlyHint is True
        assert native[name].annotations.destructiveHint is False


def test_journal_day_continuation_preserves_scope_revision_and_local_day(monkeypatch):
    from services.agent_memory import journal_activity, journal_body

    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-journal-reference")
    sb = Database()
    common = {
        "user_id": OWNER,
        "folder_id": FOLDER,
        "session_id": "native-session",
        "agent": "codex",
        "title": "Work",
        "body": "Repeated evidence. " * 400,
    }
    inside = [
        {**common, "entry_id": "a", "captured_at": "2026-11-06T04:00:00+00:00"},
        {**common, "entry_id": "b", "captured_at": "2026-11-07T02:00:00+00:00"},
    ]
    sb.rows["agent_journal_search_entries"] = inside + [
        {**common, "entry_id": "prior", "captured_at": "2026-11-06T02:59:00+00:00"},
        {**inside[0], "session_id": "other-session", "entry_id": "other"},
        {**inside[0], "user_id": "foreign", "entry_id": "foreign"},
    ]
    begin, end = bounds("2026-11-06", "2026-11-06", tz="America/Sao_Paulo")
    activity = journal_activity(
        sb, OWNER, [FOLDER], begin, end, "America/Sao_Paulo", session="native-session"
    )
    reference = activity["days"][0]["reference"]
    original_reference = reference
    parts = []
    while reference:
        result = read_memory(sb, OWNER, [FOLDER], reference, char_limit=1000)
        row = result["evidence"][0]
        assert row["provenance"] == "journal_report"
        assert row["char_start"] == sum(map(len, parts))
        assert "raw_record" not in row
        parts.append(row["excerpt"])
        reference = result["next_reference"]
    assert "".join(parts) == journal_body(inside)
    with pytest.raises(HTTPException) as denied:
        read_memory(sb, OWNER, [SIBLING], original_reference)
    assert denied.value.status_code == 404
    with pytest.raises(HTTPException) as denied:
        read_memory(sb, "another-owner", [FOLDER], original_reference)
    assert denied.value.status_code == 404
    inside[0]["body"] = "Revised after discovery"
    with pytest.raises(HTTPException) as changed:
        read_memory(sb, OWNER, [FOLDER], original_reference)
    assert changed.value.status_code == 409
    assert changed.value.detail == {"code": "journal_revision_changed_search_again"}


def test_public_mcp_uses_key_authority_and_narrowing_not_model_owner_ids():
    import mcp_server

    token = mcp_server._current_user_id.set(OWNER)
    scope = mcp_server._current_scope_folder_id.set(ROOT)
    try:
        with (
            patch("mcp_server.get_supabase_thread_safe", return_value=Database()),
            patch("mcp_server._descendant_folder_ids", return_value=[ROOT, FOLDER, SIBLING]),
            patch(
                "services.agent_memory.search_memory", return_value={"status": "ok", "matches": []}
            ) as search,
        ):
            response = json.loads(
                mcp_server.search_agent_history(
                    query="heap", folder="repo", as_of="2026-11-05", timezone="America/Sao_Paulo"
                )
            )
            assert response["status"] == "ok"
            assert search.call_args.args[1:] == (OWNER, [ROOT, FOLDER, SIBLING])
            assert search.call_args.kwargs["folder"] == "repo"
            assert search.call_args.kwargs["as_of"] == "2026-11-05"
    finally:
        mcp_server._current_user_id.reset(token)
        mcp_server._current_scope_folder_id.reset(scope)


def test_native_chat_receives_browser_timezone_and_memory_tool_contract():
    from unittest.mock import MagicMock

    from services.ai.chat import prepare_turn

    sb = MagicMock()
    q = sb.table.return_value
    for method in ["select", "eq", "limit", "order"]:
        getattr(q, method).return_value = q
    q.execute.return_value.data = []
    sb.rpc.side_effect = lambda name, body: SimpleNamespace(
        execute=lambda: SimpleNamespace(data={"request": body["p_request"]})
    )
    with (
        patch("services.ai.chat.get_supabase_thread_safe", return_value=sb),
        patch("services.ai.chat.descendant_folder_ids", return_value=[FOLDER]),
        patch("services.ai.chat.execute_tool", return_value="No document evidence"),
        patch("services.ai.chat.save_trace"),
        patch(
            "services.agent_memory_tools.memory_time_context",
            side_effect=[
                "Current local timestamp: first; user timezone: America/Sao_Paulo. Monday",
                "Current local timestamp: second; user timezone: America/Sao_Paulo. Monday",
            ],
        ),
    ):
        result = prepare_turn(
            owner_id=OWNER,
            conversation_id="conversation",
            content="What did we work on this week?",
            turn_id="turn",
            model="sonnet",
            mode="deep",
            folder_id=FOLDER,
            filename=None,
            user_timezone="America/Sao_Paulo",
        )
        next_turn = prepare_turn(
            owner_id=OWNER,
            conversation_id="conversation",
            content="And yesterday?",
            turn_id="next-turn",
            model="sonnet",
            mode="deep",
            folder_id=FOLDER,
            filename=None,
            user_timezone="America/Sao_Paulo",
        )
    request = result["request"]
    assert request["metadata"]["user_timezone"] == "America/Sao_Paulo"
    context = json.loads(request["prompt"])["time_context"]
    assert "user timezone: America/Sao_Paulo" in context
    assert "Monday" in context
    assert "Current local timestamp:" not in request["system_prompt"]
    assert next_turn["request"]["system_prompt"] == request["system_prompt"]
    assert json.loads(next_turn["request"]["prompt"])["time_context"] != context
    assert {"search_agent_history", "read_agent_evidence"} <= set(request["tool_allowlist"])
    # Timezone is frozen in the prepared body, not added to user-intent equality;
    # resuming an existing turn from another computer doesn't reinterpret it.
    assert "timezone" not in request["metadata"]["intent"]


@pytest.mark.parametrize("evidence_mode", ["hydrate", "cached_preview"])
def test_fresh_mcp_transport_search_then_expand_preserves_time_scope(monkeypatch, evidence_mode):
    from fastapi.testclient import TestClient

    import mcp_server

    sb = archive()
    full = "exec\nGOMEMLIMIT=3GiB"
    row = {
        "folder_id": FOLDER,
        "session_id": SESSION,
        "event_id": "1" * 64,
        "char_start": 0,
        "char_length": len(full),
        "record_sequence": 1,
        "native_session_id": "native",
        "agent": "codex",
        "event_at": "2026-11-05T23:00:00+00:00",
        "role": "tool",
        "event_type": "tool_call",
        "source_truncated": False,
    }
    sb.rpc = lambda name, body: SimpleNamespace(
        execute=lambda: SimpleNamespace(
            data={
                "matches": [row],
                "total_matches": 1,
                "index_pending_objects": 0,
                "has_more": False,
            }
        )
    )
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-only-reference-key")
    headers = {"Authorization": "Bearer fixture", "Accept": "application/json, text/event-stream"}

    def decoded(response):
        assert response.status_code == 200
        payload = next(line[6:] for line in response.text.splitlines() if line.startswith("data: "))
        message = json.loads(payload)
        return json.loads(message["result"]["content"][0]["text"])

    with (
        patch.object(mcp_server, "_verify_api_key", return_value=(OWNER, ROOT)),
        patch.object(mcp_server, "_descendant_folder_ids", return_value=[ROOT, FOLDER, SIBLING]),
        patch.object(mcp_server, "get_supabase_thread_safe", return_value=sb),
        patch.object(mcp_server, "get_supabase", return_value=sb),
        patch.object(mcp_server.mcp, "_session_manager", None),
        TestClient(mcp_server.build_app()) as client,
    ):
        initialized = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "memory-test", "version": "1"},
                },
            },
        )
        assert initialized.status_code == 200
        headers["Mcp-Session-Id"] = initialized.headers["Mcp-Session-Id"]
        client.post(
            "/mcp", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        result = decoded(
            client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "search_agent_history",
                        "arguments": {
                            "query": "Go memory budget",
                            "folder": "repo",
                            "as_of": "2026-11-05",
                            "timezone": "America/Sao_Paulo",
                            "evidence_mode": evidence_mode,
                        },
                    },
                },
            )
        )
        match = result["matches"][0]
        if evidence_mode == "cached_preview":
            assert match["excerpt"] == ""
            assert match["requires_evidence_read"] is True
        else:
            assert match["excerpt"] == full
        result = decoded(
            client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "read_agent_evidence",
                        "arguments": {
                            "reference": result["matches"][0]["reference"],
                            "after_records": 3,
                        },
                    },
                },
            )
        )
        assert len(result["evidence"]) == 1
        assert result["time_scope"]["before_exclusive"] == "2026-11-06T03:00:00+00:00"


def test_search_uses_indexed_prefix_without_storage_but_deep_hits_verify_original(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-only-reference-key")
    sb = archive()
    event = sb.rows["agent_evidence_events"][0]
    hit = {
        **event,
        "native_session_id": "native",
        "agent": "codex",
        "char_start": 0,
        "char_length": 20,
        "content_preview": "exec\nGOMEMLIMIT=3GiB",
    }
    hit["char_length"] = len(hit["content_preview"])
    sb.rpc = lambda *_: SimpleNamespace(
        execute=lambda: SimpleNamespace(data={"matches": [hit], "has_more": False})
    )
    with patch("services.agent_memory.original_text", side_effect=AssertionError("Storage read")):
        result = search_memory(sb, OWNER, [FOLDER], query="memory")
    assert result["matches"][0]["excerpt"] == "exec\nGOMEMLIMIT=3GiB"
    assert result["matches"][0]["provenance"] == "command_only"
    hit["content_preview"] = "exec"
    result = search_memory(sb, OWNER, [FOLDER], query="memory")
    assert result["matches"][0]["excerpt"] == "exec\nGOMEMLIMIT=3GiB"


def test_memory_backfill_publishes_complete_only_after_all_batches():
    from services.agent_memory_index import index_pending_memory

    sb = Database()
    sb.rows["agent_evidence_objects"] = [
        {
            "session_id": SESSION,
            "object_id": "segment",
            "kind": "segment",
            "committed_revision": 1,
            "indexed_parser_version": 1,
            "memory_index_version": 0,
            "first_record": 1,
            "descriptor": {"first_record": 1},
        }
    ]
    store = SimpleNamespace(sb=sb, _query=sb.table, download=lambda _: b"private fixture")
    event = {"event_id": "e", "displayable": True, "_content": "x" * 251000}
    with (
        patch("services.agent_memory_index.iter_segment", return_value=iter([event])),
        patch("services.agent_memory_index.rpc") as publish,
    ):
        index_pending_memory(store, {"id": SESSION})
    batches = [call.args[2] for call in publish.call_args_list]
    assert len(batches) == 2
    assert batches[0]["p_reset"] is True and batches[0]["p_complete"] is False
    assert len(batches[0]["p_chunks"]) == 250
    assert batches[1]["p_reset"] is False and batches[1]["p_complete"] is True
    assert len(batches[1]["p_chunks"]) == 1


@pytest.mark.parametrize("fraction", ["", ".3", ".33", ".333", ".3333", ".33333", ".333333"])
def test_postgres_timestamps_accept_variable_fraction_precision(fraction, monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-journal-reference")
    from services.agent_memory import journal_activity

    sb = Database()
    sb.rows["agent_journal_search_entries"] = [
        {
            "user_id": OWNER,
            "folder_id": FOLDER,
            "session_id": "native",
            "agent": "codex",
            "title": "Reported work",
            "summary": "Reported work",
            "captured_at": "2026-11-06T02:10:12" + fraction + "+00:00",
            "entry_id": "entry",
        }
    ]
    result = journal_activity(sb, OWNER, [FOLDER], None, None, "America/Sao_Paulo")
    assert result["days"][0]["date"] == "2026-11-05"
    assert bounds(as_of="2026-11-06T02:10:12" + fraction + "+00:00")[1].startswith(
        "2026-11-06T02:10:12."
    )


def test_chat_memory_pages_keep_locators_and_sources_with_bounded_excerpts():
    from services.agent_memory_tools import execute_memory_tool
    from services.citations import CitationRegistry

    response = {
        "matches": [
            {
                "folder_id": FOLDER,
                "session_id": SESSION,
                "event_id": str(i) * 64,
                "record_sequence": i,
                "recorded_at": "2026-11-06T12:00:00Z",
                "role": "tool",
                "reference": "r" * 600,
                "excerpt": "x" * 900 + " GOMEMLIMIT=4GiB " + "y" * 480,
            }
            for i in range(10)
        ],
        "scope": [{"id": FOLDER, "name": "repo"}],
        "has_more": True,
        "next_offset": 10,
        "activity": {
            "days": [
                {
                    "folder_id": FOLDER,
                    "session_id": str(i),
                    "date": "2026-11-06",
                    "entry_id": str(i),
                    "captured_at": "2026-11-06T12:00:00Z",
                    "summary": "中" * 3000,
                }
                for i in range(10)
            ],
            "has_more": True,
            "next_offset": 10,
        },
    }
    trace = []
    citations = CitationRegistry()
    with patch("services.agent_memory_tools.search_memory", return_value=response) as search:
        encoded = execute_memory_tool(
            Database(),
            "search_agent_history",
            {"query": "GOMEMLIMIT"},
            OWNER,
            [FOLDER],
            citations=citations,
            debug_retrieval=trace,
        )
        assert search.call_args.kwargs["limit"] == 10
    result = json.loads(encoded)
    assert len(encoded.encode()) < 60000
    assert len(trace) == len(citations.entries()) == 20
    assert all(
        len(r["excerpt"]) <= 1200 and "GOMEMLIMIT" in r["excerpt"] for r in result["matches"]
    )
    assert all(r["reference"] == "r" * 600 and r["excerpt_has_more"] for r in result["matches"])
    assert all(
        len(r["summary"].encode()) <= 2000 and r["summary_truncated"]
        for r in result["activity"]["days"]
    )
    assert result["next_offset"] == 10 and result["has_more"]
    assert "2026-11-06 tool" in citations.entries()[0]["source"]
    assert citations.entries()[0]["url"].endswith("event=" + "0" * 64)


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("search_agent_history", {"limit": 50}),
        ("search_agent_history", {"limit": True}),
        ("read_agent_evidence", {"reference": "x", "char_limit": 16001}),
        ("read_agent_evidence", {"reference": "x", "before_records": 3}),
    ],
)
def test_chat_rejects_pages_that_exceed_inline_transport_limits(name, arguments):
    from services.agent_memory_tools import execute_memory_tool

    result = json.loads(execute_memory_tool(Database(), name, arguments, OWNER, [FOLDER]))
    assert result["status"] == "error"


def test_journal_continuation_citations_identify_the_page_without_original_links():
    from services.agent_memory_tools import execute_memory_tool
    from services.citations import CitationRegistry

    citations = CitationRegistry()
    for start in [0, 1000]:
        result = {
            "source_kind": "journal_day",
            "date": "2026-11-06",
            "folder_id": FOLDER,
            "session_id": "native-session",
            "repository": "repo",
            "evidence": [
                {
                    "event_id": "a" * 64,
                    "source_kind": "journal_day",
                    "char_start": start,
                    "recorded_at": "2026-11-07T02:00:00+00:00",
                    "role": "journal",
                    "excerpt": "Relevant report " + str(start),
                }
            ],
        }
        with patch("services.agent_memory_tools.read_memory", return_value=result):
            encoded = execute_memory_tool(
                Database(),
                "read_agent_evidence",
                {"reference": "signed"},
                OWNER,
                [FOLDER],
                citations=citations,
            )
        assert json.loads(encoded)["evidence"][0]["citation"]
    entries = citations.entries()
    assert len(entries) == 2
    assert all("2026-11-06 dated entries" in entry["source"] for entry in entries)
    assert all(entry["url"] is None for entry in entries)


def test_explicit_identifiers_prevent_generic_latest_records_from_burying_outcomes():
    from services.agent_memory import technical_terms

    assert technical_terms("What about GOMEMLIMIT memory_index_version 4GiB SDK #476 THIS?") == [
        "476",
        "4gib",
        "gomemlimit",
        "memory_index_version",
        "sdk",
    ]
    sb = Database()
    calls = []

    def lookup(name, arguments):
        calls.append(arguments)
        return SimpleNamespace(
            execute=lambda: SimpleNamespace(
                data={
                    "matches": [],
                    "total_matches": 20,
                    "has_more": False,
                }
            )
        )

    sb.rpc = lookup
    result = search_memory(
        sb,
        OWNER,
        [FOLDER],
        query="GOMEMLIMIT player memory usage",
        from_date="2026-11-02",
        through_date="2026-11-06",
        tz="America/Sao_Paulo",
        order="latest",
        offset=10,
    )
    assert len(calls) == 1  # Empty page does not trigger a broader fallback.
    assert calls[0]["p_terms"] == ["gomemlimit", "memory", "player", "usage"]
    assert calls[0]["p_identifiers"] == ["gomemlimit"]
    assert calls[0]["p_order"] == "latest_page"
    assert calls[0]["p_before"] == "2026-11-07T03:00:00+00:00"
    assert result["search_terms"] == calls[0]["p_terms"]
    assert result["matching_mode"] == "identifier_boosted"


def test_unmatched_identifier_preserves_authority_and_dates_and_is_explicit():
    sb = Database()
    calls = []

    def lookup(name, arguments):
        calls.append(arguments)
        return SimpleNamespace(
            execute=lambda: SimpleNamespace(
                data={
                    "matches": [],
                    "total_matches": 2,
                    "unmatched_identifiers": ["unseen_symbol"],
                    "has_more": True,
                    "total_matches_is_lower_bound": True,
                }
            )
        )

    sb.rpc = lookup
    result = search_memory(
        sb,
        OWNER,
        [FOLDER],
        query="UNSEEN_SYMBOL player memory",
        from_date="2026-11-06",
        as_of="2026-11-06T12:00:00-03:00",
        tz="America/Sao_Paulo",
        order="latest",
    )
    assert len(calls) == 1
    assert calls[0]["p_folder_ids"] == [FOLDER]
    assert calls[0]["p_before"] == "2026-11-06T15:00:00.000001+00:00"
    assert result["matching_mode"] == "identifier_boosted"
    assert result["unmatched_identifiers"] == ["unseen_symbol"]
    assert set(result["search_terms"]) == {"unseen_symbol", "player", "memory"}

    assert result["total_matches_is_lower_bound"] is True
    assert "lower bound" in result["interpretation"]


def test_acronym_keeps_distinguishing_words_and_expansions():
    from services.agent_memory import lexical_terms

    sb = Database()
    calls = []

    def lookup(name, args):
        calls.append((name, args))
        return SimpleNamespace(
            execute=lambda: SimpleNamespace(
                data={"matches": [], "total_matches": 0, "has_more": False}
            )
        )

    sb.rpc = lookup
    result = search_memory(
        sb, OWNER, [FOLDER], query="newer SDK package link", queries=["missing archive symbols"]
    )
    assert result["search_terms"] == [
        "archive",
        "link",
        "missing",
        "newer",
        "package",
        "sdk",
        "symbols",
    ]
    assert calls[0][0] == "search_agent_memory_v2"
    assert {"garbage", "collector", "gc"} <= set(lexical_terms(["garbage collector"]))


def test_short_explicit_issue_number_is_search_not_an_activity_overview():
    sb = Database()
    sb.rpc = lambda *_: SimpleNamespace(
        execute=lambda: SimpleNamespace(
            data={
                "matches": [],
                "total_matches": 0,
                "has_more": False,
            }
        )
    )
    result = search_memory(sb, OWNER, [FOLDER], query="#1")
    assert result["search_terms"] == ["1"]
    assert result["activity"]["matching_mode"] == "topical"
    assert result["selection"] == "time_diverse_relevance"


def test_overview_keeps_all_dated_updates_and_original_only_activity(monkeypatch):
    from services.agent_memory_tools import execute_memory_tool

    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-overview-reference")
    entries = [
        {
            "folder_id": FOLDER,
            "session_id": "native",
            "agent": "codex",
            "title": "Cumulative title is not a dated outcome",
            "entry_id": str(i),
            "captured_at": f"2026-11-06T12:{i:02d}:00+00:00",
            "body": f"Update {i}: " + "long reported investigation " * 40,
        }
        for i in range(30)
    ]
    entries[-1]["body"] = "Final correction: deployment remains unverified."
    original = {
        "folder_id": SIBLING,
        "session_id": SESSION,
        "native_session_id": "other-native",
        "agent": "codex",
        "date": "2026-11-06",
        "event_count": 17,
    }
    snapshot = {
        "entries": entries,
        "entry_count": 30,
        "original_days": [original],
        "original_day_count": 1,
        "index_pending_objects": 0,
        "snapshot_at": "2026-11-09T20:00:00Z",
    }
    with patch("services.agent_memory_overview.rpc", return_value=snapshot) as call:
        value = json.loads(
            execute_memory_tool(
                Database(),
                "search_agent_history",
                {"projection": "overview", "query": ""},
                OWNER,
                [FOLDER, SIBLING],
            )
        )
    assert call.call_count == 1  # No original body loading or model-driven page rounds.
    assert call.call_args.args[1] == "agent_memory_overview"
    assert value["inventory_complete"] is True
    assert value["activity"]["has_more"] is False
    day = value["activity"]["days"][0]
    assert len(day["summary"]) > 2000  # Wrapper must not silently erase late updates.
    assert all(f"Update {i}:" in day["summary"] for i in range(29))
    assert "Final correction: deployment remains unverified." in day["summary"]
    assert value["original_activity"][0]["native_session_id"] == "other-native"
    assert day["reference"] and day["summary_truncated"]
    snapshot["index_pending_objects"] = 1
    with patch("services.agent_memory_overview.rpc", return_value=snapshot):
        value = search_memory(Database(), OWNER, [FOLDER, SIBLING], projection="overview")
    assert value["inventory_complete"] is False
    assert value["coverage"] == "original_index_pending"
    assert value["index_pending_objects"] == 1
    snapshot["index_pending_objects"] = 0
    snapshot["entry_count"] = 2001
    with patch("services.agent_memory_overview.rpc", return_value=snapshot):
        value = search_memory(Database(), OWNER, [FOLDER, SIBLING], projection="overview")
    assert value["inventory_complete"] is False
    assert value["coverage"] == "inventory_limit_reached_narrow_dates"


@pytest.mark.parametrize(
    "arguments",
    [
        {"query": "deployment"},
        {"as_of": "2026-11-06"},
        {"offset": 10},
        {"queries": ["RSS"]},
        {"order": "latest"},
    ],
)
def test_overview_rejects_incompatible_search_semantics(arguments):
    with pytest.raises(HTTPException) as exc:
        search_memory(Database(), OWNER, [FOLDER], projection="overview", **arguments)
    assert exc.value.status_code == 422


def test_large_authority_can_narrow_before_applying_search_scope_cap(monkeypatch):
    sb = Database()
    allowed = [ROOT, SIBLING, *[f"other-{i}" for i in range(100)], FOLDER]
    with pytest.raises(HTTPException) as exc:
        folders_in_scope(sb, OWNER, allowed)
    assert exc.value.detail["code"] == "scope_too_broad"
    assert [r["id"] for r in folders_in_scope(sb, OWNER, allowed, "repo")] == [FOLDER]

    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-large-scope-reference")
    row = {
        "folder_id": FOLDER,
        "user_id": OWNER,
        "session_id": "journal",
        "agent": "codex",
        "title": "journal",
        "captured_at": "2026-11-06T12:00:00+00:00",
        "entry_id": "one",
        "body": "Dated note",
    }
    sb.rows["agent_journal_search_entries"] = [row]
    day = journal_activity(sb, OWNER, [FOLDER], None, None, "UTC")["days"][0]
    assert read_memory(sb, OWNER, allowed, day["reference"])["status"] == "ok"
    with pytest.raises(HTTPException) as exc:
        read_memory(sb, OWNER, [SIBLING], day["reference"])
    assert exc.value.status_code == 404


def test_accented_lexical_terms_are_not_split():
    assert lexical_terms(["operação ação compactação memória revisão"]) == [
        "ação",
        "compactação",
        "memória",
        "operação",
        "revisão",
    ]


def test_final_search_page_stops_at_the_offset_cap():
    sb = Database()
    with patch(
        "services.agent_memory.rpc",
        return_value={"matches": [], "total_matches": 16384, "has_more": True},
    ):
        page = search_memory(sb, OWNER, [FOLDER], query="relay", limit=50, offset=10000)
    assert page["next_offset"] is None
    assert page["has_more"] is False
    assert page["pagination_limited"] is True


def test_capped_inventory_reference_reads_the_selected_journal_snapshot(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-capped-journal-reference")
    start = datetime(2026, 11, 6, 12, tzinfo=UTC)
    entries = [
        {
            "folder_id": FOLDER,
            "user_id": OWNER,
            "session_id": "large-journal",
            "agent": "codex",
            "title": "journal",
            "entry_id": f"{i:04d}",
            "captured_at": (start + timedelta(seconds=i)).isoformat(),
            "body": f"Journal control observation {i}.",
        }
        for i in range(2050)
    ]
    sb = Database()
    sb.rows["agent_journal_search_entries"] = entries
    snapshot = {
        "entries": entries[:2000],
        "entry_count": len(entries),
        "original_days": [],
        "original_day_count": 0,
        "index_pending_objects": 0,
        "snapshot_at": start.isoformat(),
    }
    with patch("services.agent_memory_overview.rpc", return_value=snapshot):
        result = search_memory(sb, OWNER, [FOLDER], projection="overview")
    assert result["inventory_complete"] is False
    assert result["coverage"] == "inventory_limit_reached_narrow_dates"
    day = result["activity"]["days"][0]
    assert day["entry_count"] == 2000
    page = read_memory(sb, OWNER, [FOLDER], day["reference"])
    assert "Journal control observation 0." in page["evidence"][0]["excerpt"]
    assert page["next_reference"]
    entries[1100]["body"] = "Modified after search."
    with pytest.raises(HTTPException) as exc:
        read_memory(sb, OWNER, [FOLDER], day["reference"])
    assert exc.value.detail["code"] == "journal_revision_changed_search_again"


def test_journal_guided_search_pins_session_and_cutoff_for_pagination():
    sb = Database()
    calls = []

    def lookup(name, arguments):
        calls.append((name, arguments))
        return SimpleNamespace(
            execute=lambda: SimpleNamespace(
                data={
                    "folder_id": FOLDER,
                    "session_id": SESSION,
                    "result": {"matches": [], "total_matches": 20, "has_more": True},
                }
            )
        )

    sb.rpc = lookup
    arguments = {"query": "memory relay", "strategy": "journal_guided"}
    result = search_memory(sb, OWNER, [FOLDER, SIBLING], session=SESSION, **arguments)
    assert result["coverage_scope"] == "selected_session"
    assert result["coverage_complete"] is False
    assert "searched only the selected original session" in result["interpretation"]
    assert result["selected_session_id"] == SESSION
    assert result["total_matches"] == 20
    assert result["scope"] == [{"id": FOLDER, "name": "repo"}]
    assert result["activity"] is None
    assert calls[-1][0] == "search_agent_memory_journal_guided"
    assert calls[-1][1]["p_session"] == SESSION
    assert calls[-1][1]["p_before"] == result["time_scope"]["before_exclusive"]
    with pytest.raises(HTTPException) as error:
        search_memory(sb, OWNER, [FOLDER, SIBLING], offset=10, **arguments)
    assert error.value.detail["code"] == "journal_page_requires_session_and_cutoff"
    search_memory(
        sb,
        OWNER,
        [FOLDER, SIBLING],
        offset=result["next_offset"],
        session=result["selected_session_id"],
        as_of=result["pagination_as_of"],
        **arguments,
    )
    assert calls[-1][1]["p_session"] == SESSION
    assert calls[-1][1]["p_before"] == calls[0][1]["p_before"]
    assert calls[-1][1]["p_offset"] == 10
    dated = search_memory(
        sb,
        OWNER,
        [FOLDER],
        session=SESSION,
        through_date="2026-11-04",
        as_of="2026-11-07T20:00:00Z",
        **arguments,
    )
    assert calls[-1][1]["p_before"] == "2026-11-05T00:00:00+00:00"
    assert dated["time_scope"]["before_exclusive"] == calls[-1][1]["p_before"]


def test_empty_journal_discovery_keeps_scope_and_cutoff_without_searching_originals():
    sb = Database()
    calls = []

    def lookup(name, arguments):
        calls.append((name, arguments))
        assert name == "discover_agent_memory_journals"
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=[]))

    sb.rpc = lookup
    cutoff = "2026-11-06T10:00:00Z"
    with patch("services.rerank.rerank") as rerank:
        result = search_memory(
            sb,
            OWNER,
            [FOLDER, SIBLING],
            query="memory relay",
            strategy="journal_guided",
            as_of=cutoff,
        )
    rerank.assert_not_called()
    assert len(calls) == 1
    assert calls[0][1]["p_before"] == "2026-11-06T10:00:00.000001+00:00"
    assert set(calls[0][1]["p_folder_ids"]) == {FOLDER, SIBLING}
    assert result["status"] == "ok"
    assert result["search_strategy"] == "journal_guided"
    assert result["follow_up_as_of"] == cutoff
    assert result["time_scope"]["before_exclusive"] == calls[0][1]["p_before"]
    assert result["journal_ranking"] == "no_candidates"
    assert result["journal_hints"] == result["matches"] == []
    assert result["coverage_scope"] == "journal_candidates"
    assert result["originals_searched"] is False
    assert result["coverage_complete"] is False
    assert result["needs_refinement"] is True
    assert "whether the work happened remains unknown" in result["interpretation"]
    assert "total_matches" not in result
    assert set(row["id"] for row in result["scope"]) == {FOLDER, SIBLING}


def test_journal_guided_rejects_originals_from_a_different_session():
    sb = Database()
    sb.rpc = lambda *_: SimpleNamespace(
        execute=lambda: SimpleNamespace(
            data={
                "session_id": SESSION,
                "folder_id": FOLDER,
                "result": {"matches": [{"session_id": "different", "folder_id": FOLDER}]},
            }
        )
    )
    with pytest.raises(HTTPException) as error:
        search_memory(
            sb, OWNER, [FOLDER], query="memory", strategy="journal_guided", session=SESSION
        )
    assert error.value.status_code == 403


@pytest.mark.parametrize("reranked", [True, False])
def test_journal_discovery_reranks_reports_without_searching_originals(reranked):
    sb = Database()
    candidates = [
        {"folder_id": FOLDER, "session_id": SESSION, "summary_excerpt": body}
        for body in ("Generic journal", "Relevant journal")
    ]

    def lookup(name, arguments):
        assert name == "discover_agent_memory_journals"
        assert arguments["p_before"] == "2026-11-05T00:00:00+00:00"
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=candidates))

    sb.rpc = lookup
    with patch(
        "services.rerank.rerank",
        side_effect=lambda _, docs, **kwargs: (
            [{**docs[1], "rerank_score": 0.7}] if reranked else []
        ),
    ) as provider:
        result = search_memory(
            sb,
            OWNER,
            [FOLDER],
            query="memory relay",
            through_date="2026-11-04",
            as_of="2026-11-06",
            strategy="journal_guided",
        )
    assert provider.call_args.args[0] == "memory relay"
    assert provider.call_args.kwargs == {"top_k": 3, "request_timeout": 1.5}
    assert provider.call_args.args[1][1]["content"] == "Relevant journal"
    assert result["matches"] == []
    assert "total_matches" not in result
    assert result["originals_searched"] is False
    assert result["coverage_complete"] is False
    assert result["journal_ranking"] == ("reranked" if reranked else "lexical_fallback")
    assert result["journal_hints"][0]["summary_excerpt"] == (
        "Relevant journal" if reranked else "Generic journal"
    )
    assert result["journal_hints"][0]["source_kind"] == "journal_report"
    assert result["journal_hints"][0]["session_id"] == SESSION
    assert result["journal_hints"][0]["follow_up_as_of"] == "2026-11-06"


@pytest.mark.parametrize("strategy", ["original", "journal_guided"])
@pytest.mark.parametrize("explicit_mode", [True, False])
def test_cached_preview_defers_deep_span_without_changing_rank_or_reference(
    monkeypatch, strategy, explicit_mode
):
    from services.agent_memory_tools import execute_memory_tool

    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "test-only-reference-key")
    expected = "GOMEMLIMIT=3GiB"
    archived = "early context " * 400 + expected
    sb = archive(archived)
    event = sb.rows["agent_evidence_events"][0]
    hit = {
        **event,
        "native_session_id": "native",
        "agent": "codex",
        "char_start": len("exec\n") + archived.index(expected),
        "char_length": len(expected),
        "content_preview": "exec\nearly context",
    }
    arguments = {"query": "memory", "as_of": "2026-11-06T00:00:00Z"}
    matches = {"matches": [hit], "total_matches": 1, "has_more": False}
    if strategy == "journal_guided":
        arguments.update(strategy=strategy, session=SESSION)
        result = {"folder_id": FOLDER, "session_id": SESSION, "result": matches}
    else:
        result = matches
    sb.rpc = lambda *_: SimpleNamespace(execute=lambda: SimpleNamespace(data=result))
    hydrated = search_memory(sb, OWNER, [FOLDER], **arguments)
    assert hydrated["matches"][0]["excerpt"] == expected
    assert "evidence_mode" not in hydrated

    debug = []
    with patch("services.agent_memory.original_text", side_effect=AssertionError("Storage read")):
        preview = json.loads(
            execute_memory_tool(
                sb,
                "search_agent_history",
                {**arguments, **({"evidence_mode": "cached_preview"} if explicit_mode else {})},
                OWNER,
                [FOLDER],
                debug_retrieval=debug,
            )
        )
    match = preview["matches"][0]
    assert preview["evidence_mode"] == "cached_preview"
    assert preview["total_matches"] == hydrated["total_matches"]
    assert preview["time_scope"] == hydrated["time_scope"]
    assert match["reference"] == hydrated["matches"][0]["reference"]
    assert match["requires_evidence_read"] is True
    assert match["excerpt_has_more"] is True
    assert match["provenance"] == "original_locator"
    assert match["excerpt"] == ""
    assert debug == []

    expanded = read_memory(sb, OWNER, [FOLDER], match["reference"])
    assert expanded["time_scope"] == hydrated["time_scope"]
    assert [record["event_id"] for record in expanded["evidence"]] == [hit["event_id"]]
    assert expected in expanded["evidence"][0]["excerpt"]
    with pytest.raises(HTTPException) as denied:
        read_memory(sb, OWNER, [SIBLING], match["reference"])
    assert denied.value.status_code == 404

    hit["content_preview"] = "exec\n" + archived
    with patch("services.agent_memory.original_text", side_effect=AssertionError("Storage read")):
        cached = search_memory(sb, OWNER, [FOLDER], evidence_mode="cached_preview", **arguments)
    assert cached["matches"][0]["excerpt"] == expected
    assert "requires_evidence_read" not in cached["matches"][0]


def test_semantic_journal_hints_have_report_citations_without_fabricated_original_links():
    from services.agent_memory_tools import execute_memory_tool
    from services.citations import CitationRegistry

    citations = CitationRegistry()
    result = {
        "status": "ok",
        "scope": [{"id": FOLDER, "name": "repo"}],
        "matches": [],
        "journal_hints": [
            {
                "folder_id": FOLDER,
                "entry_id": "entry",
                "source_sha256": "b" * 64,
                "captured_at": "2026-11-05T12:00:00Z",
                "summary_excerpt": "Reported replay test",
            }
        ],
    }
    with patch("services.agent_memory_tools.search_memory", return_value=result):
        out = json.loads(
            execute_memory_tool(
                Database(),
                "search_agent_history",
                {"query": "similar earlier test", "strategy": "semantic"},
                OWNER,
                [FOLDER],
                citations=citations,
            )
        )
    assert out["journal_hints"][0]["citation"] == "[1]"
    entry = citations.entries()[0]
    assert entry["source"].startswith("Agent journal /") and "reported work" in entry["source"]
    assert entry["url"] is None
    assert entry["excerpt"] == "Reported replay test"


@pytest.mark.parametrize("as_of,expected", [(None, "journal_guided"), ("2026-11-10", "original")])
def test_empty_semantic_bank_uses_legacy_history_once_and_keeps_cutoff(as_of, expected):
    from services.agent_memory import search_memory

    empty = {"matches": [], "journal_hints": [], "semantic_memory": {"status": "ready"}}
    with (
        patch("services.hindsight_memory.discover", return_value=empty) as discover,
        patch(
            "services.agent_memory.search_memory", return_value={"status": "ok", "matches": []}
        ) as legacy,
    ):
        result = search_memory(
            Database(),
            OWNER,
            [FOLDER],
            query="similar earlier experiment",
            strategy="semantic",
            as_of=as_of,
        )
    assert discover.call_count == legacy.call_count == 1
    assert legacy.call_args.kwargs["strategy"] == expected
    assert legacy.call_args.kwargs["as_of"] == as_of
    assert result["semantic_memory"]["fallback"] == expected


def test_memory_outage_does_not_turn_into_a_claim_that_no_work_happened():
    from services.agent_memory import search_memory

    with (
        patch(
            "services.hindsight_memory.discover",
            return_value={
                "matches": [],
                "journal_hints": [],
                "semantic_memory": {"status": "unavailable"},
            },
        ),
        patch(
            "services.agent_memory.search_memory", side_effect=HTTPException(503, "query_timeout")
        ),
    ):
        result = search_memory(
            Database(), OWNER, [FOLDER], query="similar earlier experiment", strategy="semantic"
        )
    assert result["status"] == "unavailable"
    assert result["semantic_memory"]["fallback"] == "unavailable"
    assert not result["coverage_complete"]
    assert "no conclusion" in result["interpretation"]


@pytest.mark.parametrize("reference", ["PR468", "pr468", "PR 468", "PR #468", "pull request 468"])
def test_pull_request_reference_spellings_share_the_numeric_identifier(reference):
    from services.agent_memory import technical_terms

    assert technical_terms("What was the status of " + reference + "?") == ["468"]


def test_pr_prefix_inside_a_code_identifier_is_preserved():
    from services.agent_memory import technical_terms

    assert technical_terms("Check mypr468 and pr468_suffix") == ["mypr468", "pr468_suffix"]


@pytest.mark.parametrize("reference", ["PR468", "pr468", "PR 468", "pull request 468"])
def test_pull_request_spellings_also_share_lexical_ranking_terms(reference):
    from services.agent_memory import lexical_terms

    assert lexical_terms(["Status of " + reference]) == lexical_terms(["Status of PR #468"])
