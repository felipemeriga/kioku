"""Manual real-corpus retrieval evaluation; measures source hits, not answer truth."""

import argparse
import json
import os
import statistics
import time
from pathlib import Path

import httpx
from kioku_hindsight.client import KiokuMemoryClient


def evaluate(root, cases_path):
    cases = json.loads(cases_path.read_text())
    results = []
    with httpx.Client(
        base_url=os.getenv("HINDSIGHT_BACKFILL_URL", "http://kioku-hindsight:8888"),
        headers={
            "Authorization": "Bearer " + os.environ["HINDSIGHT_API_TENANT_API_KEY"]
        },
        timeout=300,
    ) as transport:
        client = KiokuMemoryClient(transport)
        for case in cases:
            started = time.monotonic()
            payload = client.recall(
                "c360-lead",
                case["query"],
                max_tokens=6000,
                as_of="2026-11-29T23:59:59Z",
            )
            facts = payload["results"]
            relevant = [
                fact
                for fact in facts
                if (fact.get("metadata") or {}).get("journal_date") in case["days"]
            ]
            text = "\n".join(fact["text"] for fact in relevant).lower()
            hit = bool(relevant) and all(
                any(term.lower() in text for term in group) for group in case["terms"]
            )
            row = {
                "id": case["id"],
                "seconds": round(time.monotonic() - started, 3),
                "source_hit": hit,
                "result_count": len(facts),
                "matching_source_facts": len(relevant),
                "results": facts,
            }
            results.append(row)
            (root / "retrieval-evaluation.json").write_text(
                json.dumps(results, indent=2)
            )
            print(
                json.dumps({k: v for k, v in row.items() if k != "results"}), flush=True
            )
    times = [row["seconds"] for row in results]
    summary = {
        "cases": len(results),
        "source_hits": sum(row["source_hit"] for row in results),
        "median_seconds": statistics.median(times),
        "maximum_seconds": max(times),
        "metric": "source-level recall candidates, not factual answer accuracy",
    }
    (root / "retrieval-summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("cases", type=Path)
    args = parser.parse_args()
    evaluate(args.directory, args.cases)
