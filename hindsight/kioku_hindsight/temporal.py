"""Kioku's strict event window over Hindsight's softly ranked candidates.

This is event-time filtering, not a knowledge-as-of guarantee. Historical
knowledge requires original record timestamps and provenance during backfill.
Filtering candidates also does not prove exhaustive historical coverage.
"""

from datetime import datetime


def _date(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else None


def strict_event_window(payload: dict, *, start: str, end: str) -> dict:
    lower, upper = _date(start), _date(end)
    if lower is None or upper is None or lower > upper:
        raise ValueError("Event window requires ordered, timezone-aware boundaries")
    selected = []
    for fact in payload["results"]:
        # An observation can consolidate later facts. Do not carry it, nor any
        # unfiltered entity summaries, source expansions or diagnostic traces.
        if fact.get("type") not in {"world", "experience"}:
            continue
        first = _date(fact.get("occurred_start"))
        raw_end = fact.get("occurred_end")
        last = _date(raw_end) if raw_end is not None else first
        if first is None or last is None or first > last:
            continue
        if first <= upper and last >= lower:
            selected.append(fact)
    return {
        "results": selected,
        "event_window": {"start": start, "end": end},
        "strict_event_window": True,
        "coverage": "filtered_candidates",
    }
