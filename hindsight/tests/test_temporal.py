import pytest
from kioku_hindsight.temporal import strict_event_window


def fact(day, **changes):
    return {
        "text": "dated record",
        "type": "world",
        "occurred_start": f"2026-11-{day}T12:00:00Z",
        **changes,
    }


def test_event_window_removes_later_facts_and_ungrounded_expansions():
    before = fact("20", document_id="original/earlier")
    response = strict_event_window(
        {
            "results": [before, fact("25"), fact("20", type="observation")],
            "entities": {"summary": "future approval"},
            "chunks": {"later": "future approval"},
            "source_facts": {"later": fact("25")},
            "trace": {"later": fact("25")},
        },
        start="2026-11-20T00:00:00Z",
        end="2026-11-22T23:59:59Z",
    )
    assert response["results"] == [before]
    assert response["coverage"] == "filtered_candidates"
    assert set(response) == {
        "results",
        "event_window",
        "strict_event_window",
        "coverage",
    }


@pytest.mark.parametrize("date", [None, "invalid", "2026-11-20T12:00:00"])
def test_unknown_or_unzoned_dates_fail_closed(date):
    response = strict_event_window(
        {"results": [fact("20", occurred_start=date)]},
        start="2026-11-20T00:00:00Z",
        end="2026-11-22T23:59:59Z",
    )
    assert response["results"] == []


def test_interval_overlap_and_timezone_offsets():
    spanning = fact("19", occurred_end="2026-11-21T12:00:00Z")
    exact_end = fact("22", occurred_start="2026-11-23T00:59:59+01:00")
    response = strict_event_window(
        {"results": [spanning, exact_end]},
        start="2026-11-20T00:00:00Z",
        end="2026-11-22T23:59:59Z",
    )
    assert response["results"] == [spanning, exact_end]


def test_invalid_window_is_rejected():
    with pytest.raises(ValueError):
        strict_event_window({"results": []}, start="2026-11-25", end="2026-11-20")


def test_invalid_event_end_is_not_replaced_with_a_convenient_start():
    response = strict_event_window(
        {"results": [fact("20", occurred_end="invalid")]},
        start="2026-11-20T00:00:00Z",
        end="2026-11-22T23:59:59Z",
    )
    assert response["results"] == []
