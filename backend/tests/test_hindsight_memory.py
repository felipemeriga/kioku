import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from services import hindsight_memory as memory
from services.agent_memory import decode_reference

OWNER = "11111111-1111-4111-8111-111111111111"
FOLDER = "22222222-2222-4222-8222-222222222222"
SESSION = "33333333-3333-4333-8333-333333333333"
EVENT = "a" * 64
SHA = "b" * 64


class Query:
    def __init__(self, rows):
        self.rows = list(rows)
        self.negated = False

    def select(self, *args):
        return self

    def eq(self, key, value):
        self.rows = [row for row in self.rows if row.get(key) == value]
        return self

    def in_(self, key, values):
        self.rows = [row for row in self.rows if row.get(key) in values]
        return self

    @property
    def not_(self):
        self.negated = True
        return self

    def is_(self, key, value):
        self.rows = [row for row in self.rows if (row.get(key) is None) != self.negated]
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows)


class Database:
    def __init__(self):
        self.rows = {
            "agent_evidence_events": [
                {
                    "user_id": OWNER,
                    "folder_id": FOLDER,
                    "session_id": SESSION,
                    "event_id": EVENT,
                    "object_id": "segment",
                    "displayable": True,
                    "inherited": False,
                    "event_at": "2026-11-20T12:00:00Z",
                    "content_preview": "Observed timeout in a real command result",
                    "content_length": 9000,
                    "record_sequence": 7,
                    "role": "tool",
                    "event_type": "tool_result",
                    "source_truncated": False,
                }
            ],
            "agent_evidence_sessions": [
                {
                    "id": SESSION,
                    "user_id": OWNER,
                    "folder_id": FOLDER,
                    "native_session_id": "native",
                    "agent": "codex",
                    "deleted_at": None,
                }
            ],
            "agent_evidence_objects": [
                {
                    "user_id": OWNER,
                    "folder_id": FOLDER,
                    "session_id": SESSION,
                    "object_id": "segment",
                    "sha256": SHA,
                    "committed_revision": 1,
                }
            ],
            "agent_journal_days": [],
            "agent_journal_search_entries": [],
        }

    def table(self, name):
        return Query(self.rows[name])


@pytest.fixture
def candidate(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "synthetic-signing-only")
    row = {
        "type": "world",
        "text": "Generated text must never be treated as the original",
        "metadata": {
            "source_kind": "original",
            "folder_id": FOLDER,
            "source_event_id": EVENT,
            "session_id": SESSION,
            "source_object_sha256": SHA,
            "char_start": "5000",
            "char_length": "900",
        },
    }
    monkeypatch.setattr(memory, "candidates", lambda *args, **kwargs: ([row], {"status": "ready"}))
    return row


def test_retrieved_text_is_replaced_with_a_signed_authorized_original_locator(candidate):
    result = memory.discover(
        Database(),
        OWNER,
        {FOLDER: "repo"},
        "similar prior attempt",
        None,
        "2026-11-21T00:00:00Z",
        "UTC",
    )
    match = result["matches"][0]
    assert match["excerpt"] == "" and match["requires_evidence_read"]
    assert "Generated text" not in json.dumps(result)
    ref = decode_reference(match["reference"])
    assert (ref["owner"], ref["folder"], ref["session"], ref["event"]) == (
        OWNER,
        FOLDER,
        SESSION,
        EVENT,
    )
    assert ref["start"] == 5000 and ref["before"] == "2026-11-21T00:00:00Z"


@pytest.mark.parametrize(
    "mutation", ["future", "deleted", "foreign_owner", "wrong_hash", "out_of_range"]
)
def test_untrusted_candidates_cannot_override_canonical_authority_or_cutoffs(candidate, mutation):
    db = Database()
    if mutation == "future":
        db.rows["agent_evidence_events"][0]["event_at"] = "2026-11-25T00:00:00Z"
    if mutation == "deleted":
        db.rows["agent_evidence_sessions"][0]["deleted_at"] = "2026-11-26T00:00:00Z"
    if mutation == "foreign_owner":
        db.rows["agent_evidence_events"][0]["user_id"] = "another-owner"
    if mutation == "wrong_hash":
        candidate["metadata"]["source_object_sha256"] = "c" * 64
    if mutation == "out_of_range":
        candidate["metadata"]["char_start"] = "9001"
    result = memory.discover(
        db, OWNER, {FOLDER: "repo"}, "question", None, "2026-11-21T00:00:00Z", "UTC"
    )
    assert result["matches"] == []


def test_preview_comes_from_canonical_event_not_model_output(candidate):
    candidate["metadata"].update(char_start="0", char_length="8")
    row = memory.discover(Database(), OWNER, {FOLDER: "repo"}, "question", None, None, "UTC")[
        "matches"
    ][0]
    assert row["excerpt"] == "Observed"
    assert not row["requires_evidence_read"]


def test_bank_alias_is_bound_to_owner(monkeypatch):
    monkeypatch.setenv(
        "HINDSIGHT_FOLDER_BANKS",
        json.dumps({FOLDER: {"owner_id": "foreign", "journal": "foreign-bank"}}),
    )
    assert memory.bank_name(OWNER, FOLDER) != "foreign-bank"
    monkeypatch.setenv(
        "HINDSIGHT_FOLDER_BANKS",
        json.dumps(
            {FOLDER: {"owner_id": OWNER, "journal": "scoped-bank", "original": "scoped-original"}}
        ),
    )
    assert memory.bank_name(OWNER, FOLDER) == "scoped-bank"


def test_recall_transport_rejects_wrong_scope_and_never_uses_observations(monkeypatch):
    monkeypatch.setenv("HINDSIGHT_URL", "http://private")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "synthetic")

    def respond(request):
        assert json.loads(request.content)["types"] == ["world", "experience"]
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "type": "world",
                        "text": "foreign",
                        "metadata": {"source_kind": "original", "folder_id": "foreign"},
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://private") as client:
        monkeypatch.setattr(memory, "transport", lambda *args: client)
        rows, coverage = memory.candidates(
            OWNER, {FOLDER: "repo"}, "question", None, None, journals=False
        )
    assert not rows and coverage["coverage_complete"] is False


def test_unavailable_native_memory_returns_explicit_degraded_coverage(monkeypatch):
    monkeypatch.setenv("HINDSIGHT_URL", "http://private")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "synthetic")
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(503)),
        base_url="http://private",
    ) as client:
        monkeypatch.setattr(memory, "transport", lambda *args: client)
        rows, coverage = memory.candidates(
            OWNER, {FOLDER: "repo"}, "question", None, None, journals=False
        )
    assert rows == [] and coverage["status"] == "unavailable"


def test_historical_recall_never_uses_revisable_journal_hints(monkeypatch):
    call = Mock(return_value=([], {"status": "ready"}))
    monkeypatch.setattr(memory, "candidates", call)
    memory.discover(
        Database(),
        OWNER,
        {FOLDER: "repo"},
        "question",
        None,
        "2026-11-21T00:00:00Z",
        "UTC",
        as_of="2026-11-20",
    )
    assert call.call_args.kwargs["journals"] is False


def test_superseded_journal_revision_cannot_supply_current_hints(monkeypatch):
    fact = {
        "type": "world",
        "text": "A generated claim about deployment",
        "metadata": {
            "source_kind": "journal",
            "folder_id": FOLDER,
            "journal_date": "2026-11-20",
            "source_sha256": "old",
        },
    }
    monkeypatch.setattr(memory, "candidates", lambda *args, **kwargs: ([fact], {"status": "ready"}))
    db = Database()
    db.rows["agent_journal_days"] = [
        {
            "user_id": OWNER,
            "folder_id": FOLDER,
            "journal_date": "2026-11-20",
            "content_sha256": "new",
        }
    ]
    result = memory.discover(db, OWNER, {FOLDER: "repo"}, "question", None, None, "UTC")
    assert result["journal_hints"] == [] and "generated claim" not in json.dumps(result)


def test_dynamic_subscription_bank_requires_actual_repository_ownership(monkeypatch):
    from fastapi import HTTPException

    from routes.hindsight import authorize_bank

    monkeypatch.setenv("HINDSIGHT_BRIDGE_TOKEN", "synthetic")
    monkeypatch.setenv("HINDSIGHT_BANK_SCOPES", "{}")
    db = SimpleNamespace(
        table=lambda name: Query([{"id": FOLDER, "user_id": OWNER, "kind": "repo"}])
    )
    monkeypatch.setattr("db.client.get_supabase_thread_safe", lambda: db)
    scope = authorize_bank(memory.bank_name(OWNER, FOLDER), "Bearer synthetic")
    assert scope.owner_id == OWNER
    foreign = "44444444-4444-4444-8444-444444444444"
    with pytest.raises(HTTPException) as denied:
        authorize_bank(memory.bank_name(foreign, FOLDER), "Bearer synthetic")
    assert denied.value.status_code == 403


def test_observations_only_navigate_to_their_provenance_not_generated_claims(monkeypatch):
    monkeypatch.setenv("HINDSIGHT_INCLUDE_OBSERVATIONS", "true")
    monkeypatch.setenv("HINDSIGHT_URL", "http://private")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "synthetic")
    source = {
        "id": "source",
        "type": "world",
        "text": "Attributed source report",
        "metadata": {"source_kind": "journal", "folder_id": FOLDER},
    }

    def respond(request):
        body = json.loads(request.content)
        assert (
            "observation" in body["types"] and body["include"]["source_facts"]["max_tokens"] == 2500
        )
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "type": "observation",
                        "text": "Generated resolution without proof",
                        "source_fact_ids": ["source", "missing"],
                    }
                ],
                "source_facts": {"source": source},
                "source_facts_truncated": True,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://private") as client:
        monkeypatch.setattr(memory, "transport", lambda *args: client)
        rows, coverage = memory.candidates(
            OWNER, {FOLDER: "repo"}, "question", None, None, originals=False
        )
    assert rows == [source]
    assert "Generated resolution" not in json.dumps(rows)
    assert coverage["coverage_complete"] is False


def test_older_journal_report_remains_discoverable_without_an_original_archive(monkeypatch):
    db = Database()
    db.rows["agent_evidence_sessions"] = []
    db.rows["agent_journal_days"] = [
        dict(user_id=OWNER, folder_id=FOLDER, journal_date="2026-10-30", content_sha256=SHA)
    ]
    db.rows["agent_journal_search_entries"] = [
        dict(
            user_id=OWNER,
            folder_id=FOLDER,
            journal_date="2026-10-30",
            entry_id="old-entry",
            session_id="old-native",
            agent="codex",
            title="DST investigation",
            summary="Reported investigation",
            body="Reported DST check",
            captured_at="2026-10-30T12:00:00Z",
        )
    ]
    fact = {
        "type": "world",
        "text": "DST check",
        "metadata": {
            "source_kind": "journal",
            "folder_id": FOLDER,
            "journal_date": "2026-10-30",
            "source_sha256": SHA,
        },
    }
    monkeypatch.setattr(memory, "candidates", lambda *args, **kwargs: ([fact], {"status": "ready"}))
    result = memory.discover(db, OWNER, {FOLDER: "repo"}, "DST", None, None, "UTC")
    hint = result["journal_hints"][0]
    assert hint["source_kind"] == "journal_report"
    assert hint["summary_excerpt"] == "Reported investigation\n\nReported DST check"
    assert not hint["originals_available"] and hint["archive_session_ids"] == []
    assert hint["session_id"] == "old-native"
    assert hint["journal_date"] == "2026-10-30"
    assert result["matches"] == []


@pytest.mark.parametrize(
    "sources,cutoff,originals,journals",
    [
        ("journals", None, False, True),
        ("originals", None, True, False),
        ("all", None, True, True),
        ("journals", "2026-11-20", True, False),
    ],
)
def test_semantic_source_selection_keeps_historical_cutoff_authoritative(
    monkeypatch, sources, cutoff, originals, journals
):
    call = Mock(return_value=([], {"status": "ready"}))
    monkeypatch.setattr(memory, "candidates", call)
    memory.discover(
        Database(),
        OWNER,
        {FOLDER: "repo"},
        "question",
        None,
        None,
        "UTC",
        as_of=cutoff,
        memory_sources=sources,
    )
    assert call.call_args.kwargs == {"originals": originals, "journals": journals}


def test_journal_hints_cover_each_retrieved_day_before_repeating_a_day(monkeypatch):
    db = Database()
    days = ["2026-11-20", "2026-11-21", "2026-11-22"]
    facts = []
    for day in days:
        db.rows["agent_journal_days"].append(
            dict(user_id=OWNER, folder_id=FOLDER, journal_date=day, content_sha256=SHA)
        )
        facts.append(
            {
                "type": "world",
                "text": "experiment status changed",
                "metadata": {
                    "source_kind": "journal",
                    "folder_id": FOLDER,
                    "journal_date": day,
                    "source_sha256": SHA,
                },
            }
        )
        for index in range(2):
            db.rows["agent_journal_search_entries"].append(
                dict(
                    user_id=OWNER,
                    folder_id=FOLDER,
                    journal_date=day,
                    entry_id=f"{day}-{index}",
                    captured_at=day + "T12:00:00Z",
                    session_id="native",
                    agent="codex",
                    title="experiment status",
                    summary="experiment report",
                    body="status changed",
                )
            )
    monkeypatch.setattr(memory, "candidates", lambda *a, **kw: (facts, {"status": "ready"}))
    result = memory.discover(db, OWNER, {FOLDER: "repo"}, "experiment status", None, None, "UTC")
    hints = result["journal_hints"]
    assert [h["journal_date"] for h in hints[:3]] == days
    assert len(hints) == 4
    assert len({h["entry_id"] for h in hints}) == 4
