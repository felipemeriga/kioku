import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "lifecycle_metrics", Path(__file__).parents[1] / "eval/lifecycle_metrics.py"
)
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)


def fixtures():
    cases = [
        {
            "id": "status",
            "category": "temporal",
            "required_fact_ids": ["merged", "environment"],
        }
    ]
    answers = [
        {
            "case_id": "status",
            "repeat": i,
            "answer": "Answer",
            "errors": [],
            "total_seconds": 10 + i,
        }
        for i in range(2)
    ]
    reviews = [
        {
            "case_id": "status",
            "repeat": i,
            "facts": {"merged": "correct", "environment": "correct"},
            "temporal_status": "correct",
            "evidence_note": "Frozen source record",
        }
        for i in range(2)
    ]
    return cases, answers, reviews


def test_omissions_do_not_become_correct_answers_or_disappear_from_coverage():
    cases, answers, reviews = fixtures()
    reviews[1]["facts"]["environment"] = "omitted"
    reviews[1]["temporal_status"] = "omitted"
    report = metrics.summarize(cases, answers, reviews)
    assert report["full_answer_accuracy_percent"] == 50
    assert report["fact_precision_percent"] == 100
    assert report["fact_coverage_percent"] == 75
    assert report["temporal_accuracy_percent"] == 50
    assert report["repeat_all_pass_percent"] == 0


def test_generation_failures_remain_in_the_accuracy_denominator():
    cases, answers, reviews = fixtures()
    answers[1]["errors"] = ["generation_failed"]
    assert (
        metrics.summarize(cases, answers, reviews)["full_answer_accuracy_percent"] == 50
    )


@pytest.mark.parametrize(
    "change", ["missing_review", "duplicate_review", "missing_fact"]
)
def test_reviews_cannot_silently_drop_hard_cases_or_facts(change):
    cases, answers, reviews = fixtures()
    if change == "missing_review":
        reviews.pop()
    elif change == "duplicate_review":
        reviews.append(reviews[0])
    else:
        del reviews[0]["facts"]["environment"]
    with pytest.raises(ValueError):
        metrics.summarize(cases, answers, reviews)
