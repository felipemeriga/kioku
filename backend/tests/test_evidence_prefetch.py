"""Source selection and coverage must not leak or invent historical context."""

import json
from datetime import datetime, timezone

import pytest

from services.evidence_prefetch import (
    date_filters,
    history_question,
    prefetch,
    source_search_query,
)

NOW = datetime(2026, 11, 9, 2, tzinfo=timezone.utc)  # Still Sunday in São Paulo.


@pytest.mark.parametrize(
    "question,expected",
    [
        ("What did we work on this week?", True),
        ("Have we tried the smaller budget?", True),
        ("Remember why we rejected the smaller budget?", True),
        ("Já tentamos reaproveitar o conteúdo dessa revisão?", True),
        ("O que a gente fez na semana passada?", True),
        ("Quais problemas tivemos ontem?", True),
        ("O que a documentação diz sobre o que fizemos?", False),
        ("What were the issues we had yesterday?", True),
        ("Summarize earlier experiments from the agent records", True),
        ("What did the documentation say about memory?", False),
        ("Where is ChargeService defined?", False),
        ("By the end of November 16, 2026, which image was tracked for prod?", True),
        ("At 17:20 UTC on November 13, 2026, was this image already deployed?", True),
        ("What does the deployment manual say about image tags as of November 13, 2026?", False),
        ("How are image versions defined?", False),
        ("What did our August 4–6, 2026 work actually establish?", True),
        ("What had my earlier experiment established?", True),
        ("Compare cache states at the end of August 4 and August 6, 2026.", True),
        ("Had the merge happened by August 6, 2026?", True),
        ("How does our scheduler work?", False),
        ("Which state does the parser use?", False),
        ("What does the manual say about our August 2026 work?", False),
        ("By November 21, 2026, how had SES promotion changed?", True),
        (
            "On November 19, 2026, did switching back from a debug workflow "
            "mean we reverted the fix?",
            True,
        ),
        ("Have we verified that fix?", True),
        ("By the end of November 11, 2026, had our shutdown change landed?", True),
        ("What does rollback() do?", False),
        ("How does the ingestion pipeline work?", False),
        ("When later sessions discussed the October incident, was its cause proven?", True),
    ],
)
def test_source_intent(question, expected):
    assert history_question(question) is expected


@pytest.mark.parametrize(
    "question,expected",
    [
        (
            "What did we work on this week?",
            {"from_date": "2026-11-02", "through_date": "2026-11-08"},
        ),
        (
            "What issues did we have yesterday?",
            {"from_date": "2026-11-07", "through_date": "2026-11-07"},
        ),
        ("Work from November 2–6, 2026", {"from_date": "2026-11-02", "through_date": "2026-11-06"}),
        ("What did we know by the end of November 5, 2026?", {"as_of": "2026-11-05"}),
        ("At the end of November 13, 2026, which image was tracked?", {"as_of": "2026-11-13"}),
        (
            "At 17:20 UTC on November 13, 2026, was it deployed?",
            {"as_of": "2026-11-13T17:20:00+00:00"},
        ),
        (
            "Before 17:20 -0300 on November 13, 2026, was it deployed?",
            {"as_of": "2026-11-13T17:19:59.999999-03:00"},
        ),
        ("At 17:20 UTC on November 31, 2026, was it deployed?", {}),
        (
            "By November 20, 2026, had we already worked on the second assister on NHL goals?",
            {"as_of": "2026-11-20"},
        ),
        ("Had we tried reconnecting by 2026-11-20?", {"as_of": "2026-11-20"}),
        ("What did we know by yesterday?", {"as_of": "2026-11-07"}),
        ("Looking only through November 14, 2026, have we tried this?", {"as_of": "2026-11-14"}),
        ("What had we tried until 2026-11-14?", {"as_of": "2026-11-14"}),
        (
            "What did we work on from 2026-11-12 through 2026-11-14?",
            {"from_date": "2026-11-12", "through_date": "2026-11-14"},
        ),
        (
            "What was changed by Mark on November 20, 2026?",
            {"from_date": "2026-11-20", "through_date": "2026-11-20"},
        ),
        ("What did we try before November 5, 2026?", {"as_of": "2026-11-04"}),
        (
            "Work from 2026-10-31 through 2026-11-02",
            {"from_date": "2026-10-31", "through_date": "2026-11-02"},
        ),
        (
            "What did we work on last month?",
            {"from_date": "2026-10-01", "through_date": "2026-10-31"},
        ),
        (
            "O que a gente fez na semana passada?",
            {"from_date": "2026-10-26", "through_date": "2026-11-01"},
        ),
        (
            "Em que trabalhamos nesta semana?",
            {"from_date": "2026-11-02", "through_date": "2026-11-08"},
        ),
        (
            "O que fizemos no mês passado?",
            {"from_date": "2026-10-01", "through_date": "2026-10-31"},
        ),
        ("O que fizemos neste mes?", {"from_date": "2026-11-01", "through_date": "2026-11-08"}),
        (
            "Quais problemas tivemos ontem?",
            {"from_date": "2026-11-07", "through_date": "2026-11-07"},
        ),
        ("O que fizemos anteontem?", {"from_date": "2026-11-06", "through_date": "2026-11-06"}),
        (
            "What did we work on the day before yesterday?",
            {"from_date": "2026-11-06", "through_date": "2026-11-06"},
        ),
        ("What did we know before the day before yesterday?", {"as_of": "2026-11-05"}),
        ("Hoje, o que a gente fez?", {"from_date": "2026-11-08", "through_date": "2026-11-08"}),
        (
            "O que fizemos de ontem pra hoje?",
            {"from_date": "2026-11-07", "through_date": "2026-11-08"},
        ),
        (
            "O que fizemos de ontem até hoje?",
            {"from_date": "2026-11-07", "through_date": "2026-11-08"},
        ),
        (
            "What did we work on from yesterday through today?",
            {"from_date": "2026-11-07", "through_date": "2026-11-08"},
        ),
        (
            "What did we work on in November 2026?",
            {"from_date": "2026-11-01", "through_date": "2026-11-08"},
        ),
        ("When later sessions discussed the October incident, was its cause proven?", {}),
        ("What is our latest setting, not whether it is deployed today?", {}),
        ("Recorded on November 31, 2026", {}),
        ("Have we fixed the SSE outage from 2026-11-12?", {}),
        (
            "As of 2026-11-21 at exactly 01:00:00 in America/New_York, what did we observe?",
            {"as_of": "2026-11-21T01:00:00-05:00"},
        ),
        (
            "What did we observe as of 2026-11-21T01:00:00-05:00?",
            {"as_of": "2026-11-21T01:00:00-05:00"},
        ),
        (
            "What did we observe before 2026-11-21T06:00:00Z?",
            {"as_of": "2026-11-21T05:59:59.999999+00:00"},
        ),
    ],
)
def test_time_is_local_and_incident_mentions_do_not_become_record_filters(question, expected):
    assert date_filters(question, "America/Sao_Paulo", NOW) == expected


def test_document_scope_cannot_expand_into_history():
    calls = []

    def execute(name, args):
        calls.append(name)
        return "Document evidence [1]"

    evidence, _ = prefetch("What did we try?", "UTC", execute, filename="only-this.pdf")
    assert calls == ["knowledge_base_search"]
    assert evidence == "Document evidence [1]"


@pytest.mark.parametrize(
    "question,overview,start,end",
    [
        ("O que a gente fez na semana passada?", True, "2026-10-26", "2026-11-01"),
        ("O que fizemos de ontem até hoje?", True, "2026-11-07", "2026-11-08"),
        ("O que fizemos de ontem pra hoje?", True, "2026-11-07", "2026-11-08"),
        ("O que fizemos para corrigir o Mongo ontem?", False, "2026-11-07", "2026-11-07"),
    ],
)
def test_portuguese_activity_preserves_dates_and_topical_queries(
    monkeypatch, question, overview, start, end
):
    monkeypatch.setattr(
        "services.evidence_prefetch.date_filters", lambda q, tz: date_filters(q, tz, NOW)
    )
    calls = []

    def execute(name, args):
        calls.append((name, args))
        return json.dumps({"status": "ok", "matches": [], "activity": {"days": []}})

    prefetch(question, "America/Sao_Paulo", execute)
    name, args = calls[0]
    assert name == "search_agent_history"
    assert args["timezone"] == "America/Sao_Paulo"
    assert args["from_date"] == start
    assert args["through_date"] == end
    if overview:
        assert args["query"] == ""
        assert args["projection"] == "overview"
    else:
        assert args["query"] == question
        assert "projection" not in args


def test_vague_current_code_question_uses_scoped_source_query_once():
    calls = []

    def execute(name, args):
        calls.append((name, args))
        return "Current source [1]"

    evidence, _ = prefetch(
        "How does the new guardrails work?",
        "UTC",
        execute,
        repo_name="c360-lead",
    )
    assert evidence == "Current source [1]"
    assert calls == [
        (
            "knowledge_base_search",
            {
                "query": (
                    "How does the guardrails work? current source code implementation in c360-lead"
                )
            },
        )
    ]


def test_source_query_adds_caller_and_failure_context_without_extra_calls():
    caller = source_search_query(
        "Who is responsible for starting the SES ingester in the backend-services code?",
        "c360-cx-video-hub-cloud",
    )
    assert "scheduler caller invokes launch function" in caller
    assert "callee implementation" in caller
    assert "in c360-cx-video-hub-cloud" in caller
    errors = source_search_query("What errors print if it can't start the ingester?", "repo")
    assert "caller logger.error catch cleanup" in errors
    assert "underlying start function thrown errors" in errors
    assert source_search_query("What did the documentation say?", "repo") == (
        "What did the documentation say?"
    )


def test_duplicate_transcript_projections_do_not_consume_both_expansions():
    expanded = []

    def execute(name, args):
        if name == "search_agent_history":
            return json.dumps(
                {
                    "matches": [
                        {"reference": "event", "excerpt": "The same captured message"},
                        {"reference": "response", "excerpt": "The same captured message"},
                        {"reference": "distinct", "excerpt": "A different source observation"},
                    ]
                }
            )
        expanded.append(args["reference"])
        return json.dumps({"evidence": []})

    prefetch("What have we tried?", "UTC", execute)
    assert expanded == ["event", "distinct"]


def test_broad_history_prefetch_returns_only_journal_hints_with_the_requested_cutoff():
    hint = {"source_kind": "journal_report", "summary_excerpt": "Upload investigation"}
    first = {"originals_searched": False, "journal_hints": [hint], "matches": []}
    evidence, calls = prefetch(
        "In payments-repo, what have we tried as of 2026-11-26T23:00:00Z?",
        "UTC",
        lambda _name, _args: json.dumps(first),
        folders=[{"id": "owned", "name": "payments-repo"}],
    )
    assert len(calls) == 1
    assert calls[0]["name"] == "search_agent_history"
    args = calls[0]["input"]
    assert args["strategy"] == "journal_guided"
    assert args["evidence_mode"] == "cached_preview"
    assert args["folder"] == "owned"
    assert args["as_of"] == "2026-11-26T23:00:00+00:00"
    assert json.loads(evidence)["pages"] == [first]
    assert json.loads(evidence)["expanded_evidence"] == []


def test_explicit_session_prefetch_uses_original_search():
    evidence, calls = prefetch(
        "What have we tried in session abcdef123456?",
        "UTC",
        lambda _name, _args: json.dumps({"matches": []}),
    )
    assert evidence
    assert calls[0]["input"]["session"] == "abcdef123456"
    assert "strategy" not in calls[0]["input"]
    assert "evidence_mode" not in calls[0]["input"]


def test_journal_identifiers_focus_a_latest_original_check_without_changing_scope():
    calls = []

    def execute(name, args):
        calls.append((name, args))
        if name == "search_agent_history":
            if args["order"] == "latest":
                return json.dumps({"matches": [{"reference": "latest", "excerpt": "merged"}]})
            return json.dumps(
                {
                    "matches": [{"reference": "initial", "excerpt": "draft"}],
                    "activity": {"days": [{"summary": "Updated PR #476 to GOMEMLIMIT=4GiB."}]},
                }
            )
        return json.dumps({"evidence": []})

    prefetch(
        "In payments-repo, what setting did we choose on November 6, 2026?",
        "UTC",
        execute,
        folders=[{"id": "authorized-folder", "name": "payments-repo"}],
    )
    searches = [a for name, a in calls if name == "search_agent_history"]
    assert len(searches) == 2
    initial, latest = searches
    assert latest["query"] == "#476 GOMEMLIMIT" and latest["order"] == "latest"
    for key in ["folder", "timezone", "from_date", "through_date"]:
        assert latest[key] == initial[key]
    assert [a["reference"] for name, a in calls if name == "read_agent_evidence"] == [
        "initial",
        "latest",
    ]


def test_history_is_prefetched_with_expansion_and_only_an_authorized_named_folder():
    calls = []

    def execute(name, args):
        calls.append((name, args))
        return json.dumps(
            {"matches": [{"reference": "signed-cutoff"}]}
            if name == "search_agent_history"
            else {"evidence": [{"excerpt": "original [1]"}]}
        )

    evidence, _ = prefetch(
        "In payments-repo, what did we try on November 5, 2026?",
        "UTC",
        execute,
        folders=[{"id": "owned", "name": "payments-repo"}],
    )
    assert calls[0][0] == "search_agent_history"
    assert calls[0][1]["folder"] == "owned"
    assert calls[0][1]["from_date"] == "2026-11-05"
    assert "strategy" not in calls[0][1]
    assert "evidence_mode" not in calls[0][1]
    assert "payments-repo" not in calls[0][1]["query"]
    assert calls[1] == (
        "read_agent_evidence",
        {"reference": "signed-cutoff", "before_records": 1, "after_records": 1, "char_limit": 4000},
    )
    assert "original [1]" in evidence


def test_overview_prefetch_pages_days_and_retains_remaining_coverage():
    calls = []

    def execute(name, args):
        calls.append(args)
        return json.dumps(
            {
                "matches": [],
                "activity": {
                    "days": [{"date": str(len(calls))}],
                    "next_offset": len(calls) * 10,
                    "has_more": True,
                },
            }
        )

    evidence, _ = prefetch("What did we work on this week?", "UTC", execute)
    pages = json.loads(evidence)["pages"]
    assert len(calls) == len(pages) == 5
    assert all(args["projection"] == "overview" and "strategy" not in args for args in calls)
    assert calls[-1]["offset"] == 40
    assert pages[-1]["activity"]["has_more"] is True


def test_dated_issue_recap_reads_the_whole_day_within_its_repository_scope():
    calls = []

    def execute(name, args):
        calls.append((name, args))
        return json.dumps({"matches": [], "activity": {"days": [], "has_more": False}})

    prefetch(
        "What issues did we have in c360-lead on November 6, 2026?",
        "America/Sao_Paulo",
        execute,
        folders=[{"id": "owned", "name": "c360-lead"}],
    )
    assert calls == [
        (
            "search_agent_history",
            {
                "query": "",
                "timezone": "America/Sao_Paulo",
                "order": "chronological",
                "from_date": "2026-11-06",
                "through_date": "2026-11-06",
                "folder": "owned",
                "projection": "overview",
            },
        )
    ]


def test_no_tools_request_does_not_silently_retrieve_documents():
    def execute(*_):
        raise AssertionError("Unexpected retrieval")

    evidence, calls = prefetch("Reply with exactly OK; do not use tools.", "UTC", execute)
    assert not calls
    assert json.loads(evidence)["source"] == "none"


def test_invalid_history_result_is_not_replaced_by_unrelated_documents():
    evidence, calls = prefetch("What did we try?", "UTC", lambda *_: "upstream unavailable")
    assert len(calls) == 1 and calls[0]["name"] == "search_agent_history"
    assert json.loads(evidence)["pages"][0]["code"] == "invalid_history_result"


def test_prefetch_uses_discovery_for_a_cutoff_overview_question():
    def execute(name, args):
        assert name == "search_agent_history"
        assert args["as_of"] == "2026-11-21"
        assert args["query"] == ""
        assert args["order"] == "latest"
        assert args.get("projection", "discovery") == "discovery"
        return json.dumps({"status": "ok", "matches": []})

    _, calls = prefetch("As of 2026-11-21, what did we work on?", "UTC", execute)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "cutoff,source", [("", "journals"), (" as of 2026-11-26T23:00:00Z", "originals")]
)
def test_semantic_prefetch_avoids_raw_bank_latency_except_for_historical_cutoffs(
    monkeypatch, cutoff, source
):
    monkeypatch.setattr("services.hindsight_memory.configured", lambda: True)
    _, calls = prefetch(
        "Have we tried stable consumer groups?" + cutoff,
        "UTC",
        lambda name, args: json.dumps({"matches": [], "journal_hints": []}),
    )
    args = calls[-1]["input"]
    assert args["strategy"] == "semantic"
    assert args["memory_sources"] == source


def test_strong_reranked_journal_report_avoids_an_unnecessary_semantic_round(monkeypatch):
    monkeypatch.setattr("services.hindsight_memory.configured", lambda: True)
    report = {
        "status": "ok",
        "originals_searched": False,
        "matches": [],
        "journal_hints": [{"rerank_score": 0.89, "source_kind": "journal_report"}],
    }
    evidence, calls = prefetch(
        "Have we tried stable consumer groups?", "UTC", lambda name, args: json.dumps(report)
    )
    assert len(calls) == 1
    assert calls[0]["input"]["strategy"] == "journal_guided"
    assert json.loads(evidence)["pages"] == [report]


@pytest.mark.parametrize("score", [0.1, None, "0.9"])
def test_weak_or_unranked_reports_do_not_block_semantic_recall(monkeypatch, score):
    monkeypatch.setattr("services.hindsight_memory.configured", lambda: True)
    weak = {
        "status": "ok",
        "originals_searched": False,
        "journal_hints": [{"rerank_score": score}],
        "matches": [],
    }
    semantic = {
        "status": "ok",
        "originals_searched": False,
        "journal_hints": [{"source_kind": "journal_report", "title": "semantic hit"}],
    }

    def execute(name, args):
        return json.dumps(weak if args["strategy"] == "journal_guided" else semantic)

    evidence, calls = prefetch("Have we tried a similar approach?", "UTC", execute)
    assert [c["input"]["strategy"] for c in calls] == ["journal_guided", "semantic"]
    assert json.loads(evidence)["pages"] == [semantic]


@pytest.mark.parametrize("spelling", ["PR42", "PR #42", "pull request 42"])
def test_explicit_pr_prefetch_reads_latest_originals_with_the_requested_cutoff(
    monkeypatch, spelling
):
    monkeypatch.setattr("services.hindsight_memory.configured", lambda: True)

    def execute(name, args):
        if name == "search_agent_history":
            return json.dumps(
                {"status": "ok", "matches": [{"reference": "signed", "excerpt": "Review pending"}]}
            )
        return json.dumps({"status": "ok", "records": []})

    _, calls = prefetch(
        f"As of 2026-08-12, had {spelling} merged in sample-repo?",
        "UTC",
        execute,
        folders=[{"id": "scoped-folder", "name": "sample-repo"}],
    )
    search = [c["input"] for c in calls if c["name"] == "search_agent_history"]
    assert len(search) == 1
    assert search[0]["query"] == "#42"
    assert search[0]["strategy"] == "original"
    assert search[0]["memory_sources"] == "originals"
    assert search[0]["order"] == "latest"
    assert search[0]["folder"] == "scoped-folder"
    assert search[0]["as_of"] == "2026-08-12"
    assert calls[-1]["input"]["reference"] == "signed"


def test_exact_pr_lookup_preserves_all_compared_references_and_session(monkeypatch):
    monkeypatch.setattr("services.hindsight_memory.configured", lambda: True)

    def execute(name, args):
        return json.dumps(
            {
                "status": "ok",
                "matches": [{"reference": "signed", "excerpt": "Original"}],
                "originals_searched": False,
            }
        )

    _, calls = prefetch(
        "Had we compared PR42 with #39 in session native-session-123 before 2026-08-12?",
        "UTC",
        execute,
    )
    args = calls[0]["input"]
    assert args["query"] == "#39 #42"
    assert args["session"] == "native-session-123"
    assert args["as_of"] == "2026-08-11"


@pytest.mark.parametrize(
    "exact_result",
    [
        {"status": "ok", "matches": []},
        {"status": "error", "detail": {"code": "evidence_query_timeout"}},
    ],
)
def test_missing_exact_pr_keeps_the_original_full_question_search(monkeypatch, exact_result):
    monkeypatch.setattr("services.hindsight_memory.configured", lambda: True)

    def execute(name, args):
        return json.dumps(
            exact_result
            if args["query"] == "#42"
            else {"status": "ok", "matches": [], "journal_hints": []}
        )

    question = "As of 2026-08-12, had PR42 landed?"
    _, calls = prefetch(question, "UTC", execute)
    assert len(calls) == 2
    assert calls[0]["input"]["query"] == "#42"
    assert calls[1]["input"]["query"] == question
    assert calls[1]["input"]["strategy"] == "semantic"
    assert calls[1]["input"]["as_of"] == calls[0]["input"]["as_of"] == "2026-08-12"


def test_pr_in_a_document_question_still_uses_document_retrieval():
    _, calls = prefetch("What does the deployment manual say about PR42?", "UTC", lambda *_: "{}")
    assert calls[0]["name"] == "knowledge_base_search"


def test_code_identifiers_containing_pr_digits_are_not_pr_navigation(monkeypatch):
    monkeypatch.setattr("services.hindsight_memory.configured", lambda: True)
    _, calls = prefetch(
        "Have we tested mypr42_suffix before?",
        "UTC",
        lambda *_: '{"status":"ok","matches":[],"journal_hints":[{"rerank_score":0.9}]}',
    )
    assert calls[0]["input"]["query"] == "Have we tested mypr42_suffix before?"
    assert calls[0]["input"]["strategy"] == "journal_guided"


def test_possessive_work_recap_uses_history_with_the_complete_explicit_period():
    _, calls = prefetch(
        "What did our August 4–6, 2026 work actually establish?",
        "UTC",
        lambda *_: '{"status":"ok","matches":[]}',
    )
    assert calls[0]["name"] == "search_agent_history"
    assert calls[0]["input"]["from_date"] == "2026-08-04"
    assert calls[0]["input"]["through_date"] == "2026-08-06"
