"""Manual synthetic pilot: requires an already-authorized bank, never reads real originals."""

import json
import os
import time
from uuid import uuid4

import httpx


def main():
    bank = os.environ["HINDSIGHT_SMOKE_BANK"]
    marker = "pilot-cache-" + uuid4().hex[:10]
    timings = {}
    with httpx.Client(
        base_url=os.environ.get("HINDSIGHT_SMOKE_URL", "http://127.0.0.1:8888"),
        headers={
            "Authorization": "Bearer " + os.environ["HINDSIGHT_API_TENANT_API_KEY"]
        },
        timeout=900,
    ) as client:
        for day, status in [("2026-11-20", "rejected"), ("2026-11-25", "approved")]:
            start = time.monotonic()
            response = client.post(
                f"/v1/default/banks/{bank}/memories",
                json={
                    "items": [
                        {
                            "content": (
                                f"Synthetic integration fixture: on {day}, the team {status} "
                                f"the {marker} experiment. This is a dated decision, not a production fact."
                            ),
                            "timestamp": day + "T12:00:00Z",
                            "document_id": f"synthetic/{marker}/{day}",
                            "metadata": {
                                "source": "integration-smoke",
                                "event_date": day,
                            },
                        }
                    ],
                    "async": False,
                },
            )
            response.raise_for_status()
            timings["retain_" + day] = round(time.monotonic() - start, 3)
        start = time.monotonic()
        response = client.post(
            f"/v1/default/banks/{bank}/memories/recall",
            json={
                "query": f"What decisions were made about {marker}?",
                "types": ["world", "experience"],
                "max_tokens": 4096,
                "budget": "low",
            },
        )
        response.raise_for_status()
        payload = response.json()
        texts = " ".join(item["text"] for item in payload["results"])
        assert marker in texts, "Recall omitted the retained synthetic resource"
        assert "rejected" in texts.lower(), "Recall omitted the earlier decision"
        assert "approved" in texts.lower(), "Recall omitted the later decision"
        timings["recall"] = round(time.monotonic() - start, 3)
        documents = {item.get("document_id") for item in payload["results"]}
        assert f"synthetic/{marker}/2026-11-20" in documents
        assert f"synthetic/{marker}/2026-11-25" in documents
        start = time.monotonic()
        historical = client.post(
            f"/v1/default/banks/{bank}/memories/recall",
            json={
                "query": f"What decision was made about {marker}?",
                "types": ["world", "experience"],
                "max_tokens": 4096,
                "budget": "low",
                "temporal_window": {
                    "start": "2026-11-20T00:00:00Z",
                    "end": "2026-11-22T23:59:59Z",
                },
            },
        )
        historical.raise_for_status()
        historical_results = historical.json()["results"]
        historical_text = " ".join(item["text"] for item in historical_results).lower()
        assert "rejected" in historical_text, (
            "Historical recall omitted the earlier decision"
        )
        assert "approved" not in historical_text, (
            "Historical recall leaked the later event"
        )
        timings["historical_recall"] = round(time.monotonic() - start, 3)
        print(
            json.dumps(
                {
                    "bank": bank,
                    "marker": marker,
                    "timings_seconds": timings,
                    "results": payload["results"],
                    "historical_results": historical_results,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
