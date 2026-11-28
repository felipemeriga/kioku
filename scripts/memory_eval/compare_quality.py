"""Compare sealed memory reports without changing cases, gold or budgets."""

import argparse
import json
from pathlib import Path

from quality_metrics import digest, save


def compare(baseline, candidate):
    for field in [
        "scorer_sha256",
        "query_sha256",
        "gold_sha256",
        "corpus_sha256",
        "policy",
        "evaluation_kind",
        "boundary",
    ]:
        if baseline[field] != candidate[field]:
            raise ValueError("Reports are not comparable: " + field)
    if {c["case_id"] for c in baseline["cases"]} != {
        c["case_id"] for c in candidate["cases"]
    }:
        raise ValueError("Case denominator changed")
    changes = {}
    for category in ["overall", *sorted(baseline["by_category"])]:
        a = (
            baseline["overall"]
            if category == "overall"
            else baseline["by_category"][category]
        )
        b = (
            candidate["overall"]
            if category == "overall"
            else candidate["by_category"][category]
        )
        if a["cases"] != b["cases"]:
            raise ValueError("Category denominator changed")
        delta = {
            "cases": a["cases"],
            "error_count_delta": b["errors"] - a["errors"],
            "at_k": {},
        }
        for k in a["at_k"]:
            delta["at_k"][k] = {
                metric + "_delta": b["at_k"][k][metric] - a["at_k"][k][metric]
                if a["at_k"][k][metric] is not None and b["at_k"][k][metric] is not None
                else None
                for metric in [
                    "pointer_recall_micro",
                    "visible_recall_micro",
                    "fully_visible_cases",
                ]
            }
        for metric in [
            "mrr",
            "activity_group_recall_macro",
            "latency_p50_ms",
            "latency_p95_ms",
        ]:
            delta[metric + "_delta"] = (
                b[metric] - a[metric]
                if a[metric] is not None and b[metric] is not None
                else None
            )
        changes[category] = delta
    old_cases = {c["case_id"]: c for c in baseline["cases"]}
    return {
        "changes": changes,
        "new_error_cases": [
            c["case_id"]
            for c in candidate["cases"]
            if c["status"] != "ok" and old_cases[c["case_id"]]["status"] == "ok"
        ],
        "resolved_error_cases": [
            c["case_id"]
            for c in candidate["cases"]
            if c["status"] == "ok" and old_cases[c["case_id"]]["status"] != "ok"
        ],
        "source_issues_before": baseline["overall"]["source_issues"],
        "source_issues_after": candidate["overall"]["source_issues"],
        "note": "Recall deltas are fractions, not percent; latency is an observed sample, not a deterministic property or significance test.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ["baseline", "candidate", "output"]:
        p.add_argument("--" + name, type=Path, required=True)
    args = p.parse_args()
    result = compare(
        json.loads(args.baseline.read_text()), json.loads(args.candidate.read_text())
    )
    result.update(
        baseline_sha256=digest(args.baseline), candidate_sha256=digest(args.candidate)
    )
    save(args.output, result)
    print(json.dumps(result))
