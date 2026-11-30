"""Aggregate evidence-reviewed answer facts; never grade by keyword presence.

Inspired by LoCoMo's reasoning categories and LongMemEval's updates/abstention
evaluation. This is a private real-corpus adaptation, not an official benchmark
score. Review facts against frozen evidence before invoking this scorer.

https://github.com/snap-research/LoCoMo
https://github.com/xiaowu0162/LongMemEval
"""

import argparse
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path


def percentage(numerator, denominator):
    return round(100 * numerator / denominator, 2) if denominator else None


def summarize(cases, answers, reviews):
    categories = {case["id"]: case["category"] for case in cases}
    if len(categories) != len(cases):
        raise ValueError("Duplicate case ID")
    indexed = {(r["case_id"], r["repeat"]): r for r in reviews}
    if len(indexed) != len(reviews):
        raise ValueError("Duplicate review")
    keys = {(a["case_id"], a["repeat"]) for a in answers}
    if len(keys) != len(answers) or set(indexed) != keys:
        raise ValueError("Every attempted answer requires exactly one review")
    required_ids = {case["id"]: set(case["required_fact_ids"]) for case in cases}
    facts = Counter()
    groups = defaultdict(list)
    repeats = defaultdict(list)
    temporal = Counter()
    abstention = Counter()
    passed = []
    unsupported = 0
    for answer in answers:
        case_id = answer["case_id"]
        review = indexed[case_id, answer["repeat"]]
        judgments = review["facts"]
        if set(judgments) != required_ids[case_id]:
            raise ValueError("Review must preserve the frozen required facts")
        if not judgments or any(
            v not in {"correct", "incorrect", "omitted"} for v in judgments.values()
        ):
            raise ValueError("Each required fact needs a supported judgment")
        if not review.get("evidence_note"):
            raise ValueError("Review requires an evidence rationale")
        extra = review.get("unsupported_claims", 0)
        if type(extra) is not int or extra < 0:
            raise ValueError("Unsupported claim count must be a nonnegative integer")
        facts.update(judgments.values())
        unsupported += extra
        ok = (
            all(v == "correct" for v in judgments.values())
            and extra == 0
            and not answer["errors"]
            and bool(answer["answer"].strip())
        )
        passed.append(ok)
        groups[categories[case_id]].append(ok)
        repeats[case_id].append(ok)
        for field, target in [
            ("temporal_status", temporal),
            ("abstention", abstention),
        ]:
            value = review.get(field)
            if value is not None:
                if value not in {"correct", "incorrect", "omitted"}:
                    raise ValueError("Unknown judgment")
                target[value] += 1
    asserted = facts["correct"] + facts["incorrect"] + unsupported
    required = sum(facts.values())
    precision = facts["correct"] / asserted if asserted else None
    recall = facts["correct"] / required if required else None
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else 0.0
    timings = sorted(a["total_seconds"] for a in answers)
    paired = [v for v in repeats.values() if len(v) >= 2]
    return {
        "metric_scope": "Reviewed facts and complete answers on private engineering cases; not official LoCoMo/LongMemEval scores",
        "attempts": len(answers),
        "planned_unique_cases": len(cases),
        "unique_cases": len(repeats),
        "unattempted_cases": sorted(set(categories) - set(repeats)),
        "repeat_counts": {k: len(v) for k, v in repeats.items()},
        "fully_correct_answers": sum(passed),
        "full_answer_accuracy_percent": percentage(sum(passed), len(answers)),
        "required_fact_counts": dict(facts),
        "unsupported_additional_claims": unsupported,
        "fact_precision_percent": percentage(facts["correct"], asserted),
        "fact_coverage_percent": percentage(facts["correct"], required),
        "fact_f1_percent": round(100 * f1, 2),
        "temporal_counts": dict(temporal),
        "temporal_accuracy_percent": percentage(
            temporal["correct"], sum(temporal.values())
        ),
        "abstention_counts": dict(abstention),
        "abstention_accuracy_percent": percentage(
            abstention["correct"], sum(abstention.values())
        ),
        "repeat_all_pass_percent": percentage(sum(all(v) for v in paired), len(paired)),
        "service_error_answers": sum(bool(a["errors"]) for a in answers),
        "categories": {
            k: {
                "correct": sum(v),
                "total": len(v),
                "accuracy_percent": percentage(sum(v), len(v)),
            }
            for k, v in groups.items()
        },
        "latency_seconds": {
            "median": statistics.median(timings) if timings else None,
            "p95": timings[max(0, math.ceil(len(timings) * 0.95) - 1)]
            if timings
            else None,
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("answers", type=Path)
    parser.add_argument("reviews", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            summarize(
                json.loads(args.cases.read_text()),
                [json.loads(line) for line in args.answers.read_text().splitlines()],
                json.loads(args.reviews.read_text()),
            ),
            indent=2,
            allow_nan=False,
        )
    )
