"""Kioku recall contract; a requested event window is always enforced locally."""

from urllib.parse import quote

import httpx

from .temporal import strict_event_window


class KiokuMemoryClient:
    def __init__(self, transport: httpx.Client):
        self.transport = transport

    def recall(
        self,
        bank_id: str,
        query: str,
        *,
        event_window: tuple[str, str] | None = None,
        max_tokens: int = 4096,
        budget: str = "low",
    ) -> dict:
        body = {"query": query, "max_tokens": max_tokens, "budget": budget}
        if event_window is not None:
            start, end = event_window
            strict_event_window({"results": []}, start=start, end=end)
            body["temporal_window"] = {"start": start, "end": end}
            body["types"] = ["world", "experience"]
        response = self.transport.post(
            f"/v1/default/banks/{quote(bank_id, safe='')}/memories/recall",
            json=body,
        )
        response.raise_for_status()
        payload = response.json()
        if event_window is not None:
            return strict_event_window(payload, start=start, end=end)
        return payload
