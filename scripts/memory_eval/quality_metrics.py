"""Deterministic source-retrieval scoring; no model judges or answer inference.

Gold contains reviewed source locators and exact quotations, not keyword answers.
Unlabelled results are unjudged, never silently treated as irrelevant. Reports
contain identifiers/counts only; raw receipts and gold must remain private.
"""

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


def stamp(value):
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Offset-aware timestamps required")
    return result


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
    ) as f:
        json.dump(value, f, indent=2, allow_nan=False, sort_keys=True)
        f.write("\n")


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * fraction) - 1)] if ordered else None


def identity(row):
    return row.get("session_id"), row.get("event_id")


def unique_records(records):
    seen = set()
    out = []
    for row in records:
        key = identity(row)
        if not all(key):
            raise ValueError("Original records require session and event IDs")
        if key not in seen:
            seen.add(key)
            out.append(row)
    return out


def journal_entry_visible(entry, summary):
    # The API can render .852+00:00 while the frozen projection has .852000+00:00.
    # Compare timestamp values, then require the complete literal body after it.
    for marker in re.finditer(r"(?m)^(\d{4}-\d{2}-\d{2}T[^\n]{1,50})\n", summary):
        try:
            if stamp(marker[1]) == stamp(entry["captured_at"]) and summary.startswith(
                entry["body"], marker.end()
            ):
                return True
        except (TypeError, ValueError):
            continue
    return False


def validate(queries, gold, db, manifest_hash):
    if gold["query_sha256"] != manifest_hash:
        raise ValueError("Gold/manifest hash mismatch")
    if queries["corpus_sha256"] != gold["corpus_sha256"]:
        raise ValueError("Gold/manifest corpus mismatch")
    frozen = json.loads(
        db.execute("SELECT value FROM metadata WHERE key='snapshot_sha256'").fetchone()[
            0
        ]
    )
    if frozen != gold["corpus_sha256"]:
        raise ValueError("Wrong frozen source corpus")
    cases = queries["queries"]
    ids = [q["case_id"] for q in cases]
    if not ids or len(set(ids)) != len(ids) or set(ids) != set(gold["cases"]):
        raise ValueError("Cases must be unique and gold coverage exact")
    ks = queries["policy"]["ks"]
    if (
        not ks
        or len(set(ks)) != len(ks)
        or any(type(k) is not int or not 1 <= k <= 50 for k in ks)
    ):
        raise ValueError("Expected unique integer k values between 1 and 50")
    if queries["policy"]["rank_budget"] < max(ks):
        raise ValueError("Metric k exceeds retrieval budget")
    for q in cases:
        case = gold["cases"][q["case_id"]]
        cutoff = stamp(q["filters"]["as_of"])
        if q["category"] != case["category"]:
            raise ValueError("Category changed")
        units = case.get("units", [])
        if q["kind"] == "activity":
            zone = ZoneInfo(q["filters"].get("timezone", "UTC"))
            expected = {
                f"{r['session_id']}|{stamp(r['captured_at']).astimezone(zone).date().isoformat()}"
                for r in db.execute("SELECT session_id,captured_at FROM journals")
                if stamp(r["captured_at"]) <= cutoff
                and q["filters"]["from_date"]
                <= stamp(r["captured_at"]).astimezone(zone).date().isoformat()
                <= q["filters"]["through_date"]
            }
            if not expected or set(case.get("activity_groups", [])) != expected:
                raise ValueError("Activity gold must cover the complete frozen period")
        if (
            q["kind"] == "original"
            and case["answerability"] == "original"
            and not units
        ):
            raise ValueError("Positive cases require evidence units")
        if len({u["id"] for u in units}) != len(units):
            raise ValueError("Duplicate evidence unit")
        for unit in units:
            if not unit["alternatives"]:
                raise ValueError("Evidence unit has no alternatives")
            for a in unit["alternatives"]:
                source = db.execute(
                    "SELECT * FROM records WHERE id=?", (a["event_id"],)
                ).fetchone()
                if (
                    not source
                    or source["session_id"] != a["session_id"]
                    or stamp(source["event_at"]) != stamp(a["recorded_at"])
                    or source["role"] != a["role"]
                    or source["source_sha256"] != a["source_sha256"]
                    or stamp(source["event_at"]) > cutoff
                    or not a["quote"]
                    or a["quote"] not in source["text"]
                ):
                    raise ValueError(
                        "Gold evidence does not match frozen original/cutoff"
                    )
    return cases


def check_source(row, db, query):
    issues = []
    try:
        recorded = stamp(row.get("recorded_at"))
        if recorded > stamp(query["filters"]["as_of"]):
            issues.append("future_record")
        day = (
            recorded.astimezone(ZoneInfo(query["filters"].get("timezone", "UTC")))
            .date()
            .isoformat()
        )
        if (
            not query["filters"].get("from_date", "0000")
            <= day
            <= query["filters"].get("through_date", "9999")
        ):
            issues.append("outside_requested_period")
    except (TypeError, ValueError):
        issues.append("unverifiable_time")
    if row.get("folder_id") != query["filters"]["folder"]:
        issues.append("wrong_folder")
    source = db.execute(
        "SELECT * FROM records WHERE id=?", (row.get("event_id"),)
    ).fetchone()
    if not source:
        issues.append("outside_frozen_inventory")
    else:
        if source["session_id"] != row.get("session_id") or source["role"] != row.get(
            "role"
        ):
            issues.append("source_identity_mismatch")
        try:
            if stamp(source["event_at"]) != stamp(row.get("recorded_at")):
                issues.append("source_time_mismatch")
        except (TypeError, ValueError):
            issues.append("source_time_mismatch")
        excerpt = row.get("excerpt") or ""
        if excerpt and excerpt not in source["text"]:
            issues.append("excerpt_not_exact_original")
    return issues


def score_case(query, case, trial, db, ks, strategy=None):
    records = unique_records(trial.get("records", []))
    expanded = trial.get("evidence", [])
    issues = Counter()
    invalid = set()
    for row in records + expanded:
        found = check_source(row, db, query)
        issues.update(found)
        if found:
            invalid.add(identity(row))
    hints = trial.get("discovery", {}).get("journal_hints", [])
    hint_sessions = set()
    for hint in hints:
        valid_hint = True
        if hint.get("folder_id") != query["filters"]["folder"]:
            issues["wrong_journal_hint_folder"] += 1
            valid_hint = False
        for field in ["captured_at", "synced_at"]:
            try:
                if stamp(hint.get(field)) > stamp(query["filters"]["as_of"]):
                    issues["future_journal_hint"] += 1
                    valid_hint = False
            except (TypeError, ValueError):
                issues["unverifiable_journal_hint_time"] += 1
                valid_hint = False
        if valid_hint:
            hint_sessions.add(hint.get("session_id"))
    units = case.get("units", [])
    discovered_units = sum(
        any(a["session_id"] in hint_sessions for a in u["alternatives"]) for u in units
    )
    context_hits = sum(
        any(
            identity(r) == (a["session_id"], a["event_id"])
            and identity(r) not in invalid
            and a["quote"] in (r.get("excerpt") or "")
            for a in unit["alternatives"]
            for r in records + expanded
        )
        for unit in units
    )
    per_k = {}
    first_rank = None
    relevant_keys = {
        (a["session_id"], a["event_id"]) for u in units for a in u["alternatives"]
    }
    facets = defaultdict(list)
    for unit in units:
        facets[unit["facet"]].append(unit["id"])
    for k in ks:
        top = records[:k]
        keys = {identity(row) for row in top} - invalid
        pointer_hits = []
        visible_hits = []
        for unit in units:
            pointer = visible = False
            for a in unit["alternatives"]:
                key = (a["session_id"], a["event_id"])
                if key not in keys:
                    continue
                pointer = True
                # A read of a neighbour must not make a missing top-k locator a hit.
                visible |= any(
                    identity(r) == key and a["quote"] in (r.get("excerpt") or "")
                    for r in top + expanded
                )
            if pointer:
                pointer_hits.append(unit["id"])
            if visible:
                visible_hits.append(unit["id"])
        per_k[str(k)] = {
            "pointer_hits": len(pointer_hits),
            "visible_hits": len(visible_hits),
            "units": len(units),
            "pointer_recall": len(pointer_hits) / len(units) if units else None,
            "visible_recall": len(visible_hits) / len(units) if units else None,
            "missing_pointer_units": [
                u["id"] for u in units if u["id"] not in pointer_hits
            ],
            "missing_visible_units": [
                u["id"] for u in units if u["id"] not in visible_hits
            ],
            "facet_visible_recall": {
                facet: sum(u in visible_hits for u in ids) / len(ids)
                for facet, ids in facets.items()
            },
            "facets": {
                facet: {
                    "visible_hits": sum(u in visible_hits for u in ids),
                    "units": len(ids),
                }
                for facet, ids in facets.items()
            },
        }
    for rank, row in enumerate(records, 1):
        if identity(row) in relevant_keys and identity(row) not in invalid:
            first_rank = rank
            break
    judged = sum(identity(r) in relevant_keys for r in records)
    activity = trial.get("activity", [])
    invalid_activity = set()
    for row in activity:
        key = f"{row.get('session_id')}|{row.get('date')}"
        if row.get("folder_id") != query["filters"]["folder"]:
            issues["wrong_activity_folder"] += 1
            invalid_activity.add(key)
        if (
            not query["filters"].get("from_date", "0000")
            <= row.get("date", "")
            <= query["filters"].get("through_date", "9999")
        ):
            issues["activity_outside_period"] += 1
            invalid_activity.add(key)
        try:
            if stamp(row.get("captured_at")) > stamp(query["filters"]["as_of"]):
                issues["future_activity_capture"] += 1
                invalid_activity.add(key)
        except (TypeError, ValueError):
            issues["unverifiable_activity_time"] += 1
            invalid_activity.add(key)
    expected = set(case.get("activity_groups", []))
    actual = {
        f"{r.get('session_id')}|{r.get('date')}" for r in activity
    } - invalid_activity
    activity_recall = len(expected & actual) / len(expected) if expected else None
    expected_entries = visible_entries = 0
    if query["kind"] == "activity":
        zone = ZoneInfo(query["filters"].get("timezone", "UTC"))
        for entry in db.execute("SELECT session_id,captured_at,body FROM journals"):
            day = stamp(entry["captured_at"]).astimezone(zone).date().isoformat()
            key = f"{entry['session_id']}|{day}"
            if key not in expected or stamp(entry["captured_at"]) > stamp(
                query["filters"]["as_of"]
            ):
                continue
            expected_entries += 1
            visible_entries += bool(entry["body"]) and any(
                f"{r.get('session_id')}|{r.get('date')}" == key
                and key not in invalid_activity
                and journal_entry_visible(entry, r.get("summary") or "")
                for r in activity
            )
    return {
        "case_id": query["case_id"],
        "category": query["category"],
        "kind": query["kind"],
        "answerability": case["answerability"],
        "status": trial["status"],
        "errors": trial.get("errors", []),
        "stage_calls": trial.get("calls", []),
        "latency_ms": trial["latency_ms"],
        "returned_unique_originals": len(records),
        "context_visible_hits": context_hits,
        "context_units": len(units),
        "known_relevant_originals": judged,
        "unjudged_originals": len(records) - judged,
        "reciprocal_rank": 1 / first_rank if first_rank else 0 if units else None,
        "metrics_at_k": per_k,
        "source_issues": dict(issues),
        "checked_source_rows": len(records) + len(expanded),
        "checked_journal_hint_timestamps": len(hints) * 2,
        "session_discovery_hits": discovered_units
        if strategy == "journal_guided" and units
        else None,
        "session_discovery_units": len(units)
        if strategy == "journal_guided" and units
        else None,
        "expected_activity_groups": len(expected),
        "returned_activity_groups": len(actual),
        "activity_group_recall": activity_recall,
        "expected_journal_entries": expected_entries,
        "fully_visible_journal_entries": visible_entries,
        "truncated_activity_groups": sum(
            r.get("summary_truncated") is True for r in activity
        ),
        "missing_activity_groups": sorted(expected - actual),
        "unexpected_activity_groups": sorted(actual - expected),
        "activity_inventory_limited": trial.get("activity_inventory_limited", False),
    }


def aggregate(rows, ks):
    positive = [r for r in rows if r["answerability"] == "original"]
    result = {
        "cases": len(rows),
        "errors": sum(r["status"] != "ok" for r in rows),
        "error_rate": sum(r["status"] != "ok" for r in rows) / len(rows),
        "latency_p50_ms": percentile([r["latency_ms"] for r in rows], 0.5),
        "latency_p95_ms": percentile([r["latency_ms"] for r in rows], 0.95),
        "original_backed_cases": len(positive),
        "context_visible_hits": sum(r["context_visible_hits"] for r in positive),
        "context_units": sum(r["context_units"] for r in positive),
        "mrr": sum(r["reciprocal_rank"] for r in positive) / len(positive)
        if positive
        else None,
        "source_issues": dict(
            sum((Counter(r["source_issues"]) for r in rows), Counter())
        ),
        "checked_source_rows": sum(r["checked_source_rows"] for r in rows),
        "checked_journal_hint_timestamps": sum(
            r["checked_journal_hint_timestamps"] for r in rows
        ),
        "at_k": {},
    }
    discovered = [r for r in rows if r["session_discovery_units"] is not None]
    result["session_discovery_recall_micro"] = (
        sum(r["session_discovery_hits"] for r in discovered)
        / sum(r["session_discovery_units"] for r in discovered)
        if discovered
        else None
    )
    calls = [c for r in rows for c in r["stage_calls"]]
    result["stages"] = {
        stage: {
            "calls": sum(c["stage"] == stage for c in calls),
            "errors": sum(c["stage"] == stage and c["status"] != "ok" for c in calls),
            "p50_ms": percentile([c["ms"] for c in calls if c["stage"] == stage], 0.5),
            "p95_ms": percentile([c["ms"] for c in calls if c["stage"] == stage], 0.95),
        }
        for stage in sorted({c["stage"] for c in calls})
    }
    for k in map(str, ks):
        scored = [r["metrics_at_k"][k] for r in positive]
        total = sum(x["units"] for x in scored)
        result["at_k"][k] = {
            "units": total,
            "pointer_recall_micro": sum(x["pointer_hits"] for x in scored) / total
            if total
            else None,
            "visible_recall_micro": sum(x["visible_hits"] for x in scored) / total
            if total
            else None,
            "pointer_recall_macro": sum(x["pointer_recall"] for x in scored)
            / len(scored)
            if scored
            else None,
            "visible_recall_macro": sum(x["visible_recall"] for x in scored)
            / len(scored)
            if scored
            else None,
            "fully_visible_cases": sum(x["visible_hits"] == x["units"] for x in scored),
            "by_facet": {
                facet: {
                    "visible_hits": sum(
                        x["facets"].get(facet, {}).get("visible_hits", 0)
                        for x in scored
                    ),
                    "units": sum(
                        x["facets"].get(facet, {}).get("units", 0) for x in scored
                    ),
                }
                for facet in sorted({f for x in scored for f in x["facets"]})
            },
        }
    overview = [r for r in rows if r["kind"] == "activity"]
    result["activity_group_recall_macro"] = (
        sum(r["activity_group_recall"] for r in overview) / len(overview)
        if overview
        else None
    )
    result["expected_journal_entries"] = sum(
        r["expected_journal_entries"] for r in overview
    )
    result["fully_visible_journal_entries"] = sum(
        r["fully_visible_journal_entries"] for r in overview
    )
    result["truncated_activity_groups"] = sum(
        r["truncated_activity_groups"] for r in overview
    )
    return result


def run(args):
    queries = json.loads(args.queries.read_text())
    gold = json.loads(args.gold.read_text())
    db = sqlite3.connect(args.corpus.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        query_hash = digest(args.queries)
        cases = validate(queries, gold, db, query_hash)
        rows = [json.loads(line) for line in args.receipt.read_text().splitlines()]
        if (
            rows[0].get("record_type") != "run"
            or rows[-1].get("record_type") != "completion"
            or rows[0].get("query_sha256") != query_hash
            or rows[0].get("corpus_sha256") != queries["corpus_sha256"]
            or rows[0].get("policy") != queries["policy"]
        ):
            raise ValueError("Incomplete, changed-policy or mismatched replay")
        trials = rows[1:-1]
        ids = [r["case_id"] for r in trials]
        if (
            len(ids) != len(set(ids))
            or set(ids) != {q["case_id"] for q in cases}
            or rows[-1].get("cases") != len(cases)
            or any(r.get("record_type") != "trial" for r in trials)
        ):
            raise ValueError("Incomplete or duplicated case denominator")
        by_id = {t["case_id"]: t for t in trials}
        if any(by_id[q["case_id"]].get("filters") != q["filters"] for q in cases):
            raise ValueError("Trial filters do not match sealed questions")
        for t in trials:
            if (
                t["status"] not in {"ok", "error"}
                or not math.isfinite(t["latency_ms"])
                or t["latency_ms"] < 0
            ):
                raise ValueError("Invalid trial status or duration")
            if (
                len(unique_records(t.get("records", [])))
                > queries["policy"]["rank_budget"]
            ):
                raise ValueError("Replay exceeded ranked-result budget")
            if (t["status"] == "error") != bool(t.get("errors")):
                raise ValueError("Inconsistent trial error status")
        ks = queries["policy"]["ks"]
        scored = [
            score_case(
                q,
                gold["cases"][q["case_id"]],
                by_id[q["case_id"]],
                db,
                ks,
                rows[0].get("strategy"),
            )
            for q in cases
        ]
        report = {
            "schema_version": 1,
            "scorer_sha256": digest(Path(__file__)),
            "query_sha256": query_hash,
            "gold_sha256": digest(args.gold),
            "receipt_sha256": digest(args.receipt),
            "corpus_sha256": queries["corpus_sha256"],
            "policy": queries["policy"],
            "implementation": rows[0].get("implementation"),
            "strategy": rows[0].get("strategy"),
            "boundary": rows[0].get("boundary"),
            "evaluation_kind": gold["evaluation_kind"],
            "generated_answer_accuracy": None,
            "precision": None,
            "abstention_accuracy": None,
            "limitations": [
                "Reviewed-source regression, not independently blind answer accuracy.",
                "Unjudged originals are not labelled irrelevant; full precision is undefined.",
                "Quote visibility is evidence availability, not correct model interpretation.",
                "Failed cases retain their evidence units in recall denominators.",
                "Journal inventory coverage is distinct from original evidence and historical truth.",
            ],
            "overall": aggregate(scored, ks),
            "by_category": {
                c: aggregate([r for r in scored if r["category"] == c], ks)
                for c in sorted({r["category"] for r in scored})
            },
            "cases": scored,
        }
        save(args.output, report)
        print(
            json.dumps(
                {"overall": report["overall"], "by_category": report["by_category"]},
                allow_nan=False,
            )
        )
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["queries", "gold", "receipt", "corpus", "output"]:
        parser.add_argument("--" + name, type=Path, required=True)
    run(parser.parse_args())
