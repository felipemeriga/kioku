import json

import httpx
from kioku_hindsight.client import KiokuMemoryClient


def test_recall_enforces_window_even_when_hindsight_returns_a_future_fact():
    earlier = {
        "type": "world",
        "text": "rejected",
        "occurred_start": "2026-11-20T12:00:00Z",
    }
    later = {
        "type": "world",
        "text": "approved",
        "occurred_start": "2026-11-25T12:00:00Z",
    }

    def respond(request):
        body = json.loads(request.content)
        assert body["temporal_window"]["end"] == "2026-11-22T23:59:59Z"
        return httpx.Response(
            200, json={"results": [earlier, later], "entities": {"later": "approved"}}
        )

    with httpx.Client(
        base_url="http://hindsight", transport=httpx.MockTransport(respond)
    ) as transport:
        result = KiokuMemoryClient(transport).recall(
            "pilot",
            "status?",
            event_window=("2026-11-20T00:00:00Z", "2026-11-22T23:59:59Z"),
        )
    assert result["results"] == [earlier]
    assert "entities" not in result
