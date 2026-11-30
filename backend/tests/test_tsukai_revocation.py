from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from postgrest.exceptions import APIError

from services.ai.chat import reconcile_pending


def test_scope_revocation_terminalizes_poison_batch_and_does_not_starve_next_healthy_turn():
    turns = [
        {"id": str(index), "owner_id": "owner", "state": "submitted", "job_id": f"job-{index}"}
        for index in range(101)
    ]
    healthy = []

    class Query:
        def __init__(self):
            self.filters = {}
            self.changes = None

        def select(self, *args):
            return self

        def in_(self, *args):
            return self

        def order(self, *args):
            return self

        def limit(self, *args):
            return self

        def eq(self, key, value):
            self.filters[key] = value
            return self

        def update(self, values):
            self.changes = values
            return self

        def execute(self):
            if self.changes:
                for turn in turns:
                    if turn["id"] == self.filters["id"]:
                        turn.update(self.changes)
                return SimpleNamespace(data=[])
            return SimpleNamespace(
                data=[
                    dict(turn)
                    for turn in turns
                    if turn["state"] in {"prepared", "submitted", "committed"}
                ][:100]
            )

    class Database:
        def table(self, *args):
            return Query()

    def reconcile(turn):
        if turn["id"] != "100":
            raise HTTPException(403, "Execution scope changed")
        healthy.append(turn["id"])

    with (
        patch("services.ai.chat.get_supabase_thread_safe", return_value=Database()),
        patch("services.ai.chat.reconcile_turn", side_effect=reconcile),
    ):
        reconcile_pending()
        assert all(
            turn["state"] == "failed" and turn["error_code"] == "scope_revoked"
            for turn in turns[:100]
        )
        assert all(turn["cancel_requested"] for turn in turns[:100])
        reconcile_pending()
    assert healthy == ["100"]


@pytest.mark.parametrize(
    ("code", "message", "present", "lookup_fails", "warns"),
    [
        ("42501", "execution ownership conflict", False, False, False),
        ("42501", "execution ownership conflict", True, False, True),
        ("42501", "execution ownership conflict", False, True, True),
        ("42501", "different authorization failure", False, False, True),
        ("57014", "query timeout", False, False, True),
    ],
)
def test_deleted_snapshot_is_verified_without_hiding_live_errors_or_starving_work(
    code, message, present, lookup_fails, warns, caplog
):
    turns = [
        {"id": "removed", "owner_id": "owner"},
        {"id": "healthy", "owner_id": "owner"},
    ]
    filters, checks, healthy = {}, [], []

    class Query:
        def select(self, *args):
            return self

        def in_(self, *args):
            return self

        def order(self, *args):
            return self

        def limit(self, *args):
            return self

        def eq(self, key, value):
            filters[key] = value
            return self

        def execute(self):
            if not filters:
                return SimpleNamespace(data=turns)
            checks.append(dict(filters))
            if lookup_fails:
                raise RuntimeError("cannot verify deletion")
            return SimpleNamespace(data=[{"id": "removed"}] if present else [])

    database = SimpleNamespace(table=lambda name: Query())

    def reconcile(turn):
        if turn["id"] == "removed":
            raise APIError({"code": code, "message": message})
        healthy.append(turn["id"])

    with (
        patch("services.ai.chat.get_supabase_thread_safe", return_value=database),
        patch("services.ai.chat.reconcile_turn", side_effect=reconcile),
    ):
        reconcile_pending()
    assert healthy == ["healthy"]
    assert ("native chat reconciliation failed" in caplog.text) == warns
    assert checks == (
        [{"id": "removed"}] if code == "42501" and message == "execution ownership conflict" else []
    )
