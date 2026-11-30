from unittest.mock import MagicMock, patch

import pytest
from postgrest.exceptions import APIError

from services.ai.accounting import record_job_usage, record_native_usage
from services.ai.client import ExecutionResult
from services.ai.scope import ExecutionScope


def test_unknown_counters_remain_null_not_zero():
    sb = MagicMock()
    with patch("services.ai.accounting.get_supabase_thread_safe", return_value=sb):
        record_native_usage(
            ExecutionScope("owner"),
            "query_rewrite",
            "haiku",
            ExecutionResult("job", "text", None, None, None, "attempt"),
        )
    row = sb.table.return_value.upsert.call_args.args[0]
    assert row["list_equivalent_usd"] is None
    assert row["usage"] is None
    assert row["complete"] is False
    assert row["billing_mode"] == "subscription"


def test_failed_and_repair_attempts_are_recorded_separately_without_summing_cumulative_counters():
    client = MagicMock()
    client.usage.return_value = {
        "attempts": [
            {
                "attempt_id": "bad",
                "status": "failed",
                "model": "haiku",
                "usage": {"complete": True, "list_equivalent_usd": 0.01, "counter_reset": False},
            },
            {
                "attempt_id": "repair",
                "status": "completed",
                "model": "haiku",
                "usage": {"complete": False, "list_equivalent_usd": None, "counter_reset": True},
            },
        ]
    }
    sb = MagicMock()
    with patch("services.ai.accounting.get_supabase_thread_safe", return_value=sb):
        record_job_usage(client, ExecutionScope("owner"), "text_to_sql", "haiku", "job")
    rows = [call.args[0] for call in sb.table.return_value.upsert.call_args_list]
    assert [row["attempt_id"] for row in rows] == ["bad", "repair"]
    assert rows[0]["outcome"] == "failed"
    assert rows[1]["usage"]["counter_reset"] is True
    assert rows[1]["list_equivalent_usd"] is None


def test_deleted_conversation_preserves_usage_without_the_optional_link():
    sb = MagicMock()
    failure = APIError(
        {
            "code": "23503",
            "message": 'violates foreign key constraint "tsukai_native_usage_conversation_id_fkey"',
            "details": "deleted",
            "hint": None,
        }
    )
    sb.table.return_value.upsert.return_value.execute.side_effect = [failure, MagicMock()]
    result = ExecutionResult(
        "job", "text", None, {"complete": True, "list_equivalent_usd": 0.01}, None, "attempt"
    )
    with patch("services.ai.accounting.get_supabase_thread_safe", return_value=sb):
        record_native_usage(
            ExecutionScope("owner", conversation_id="deleted"), "rag_agent", "haiku", result
        )
    rows = [c.args[0] for c in sb.table.return_value.upsert.call_args_list]
    assert rows[0]["conversation_id"] == "deleted"
    assert rows[1] == {**rows[0], "conversation_id": None}
    assert rows[1]["owner_id"] == "owner"
    assert rows[1]["usage"] == result.usage


@pytest.mark.parametrize(
    "code,constraint",
    [
        ("23503", "tsukai_native_usage_owner_id_fkey"),
        ("42501", "tsukai_native_usage_conversation_id_fkey"),
    ],
)
def test_accounting_does_not_hide_owner_or_authorization_failures(code, constraint):
    sb = MagicMock()
    failure = APIError(
        {
            "code": code,
            "message": f'violates constraint "{constraint}"',
            "details": None,
            "hint": None,
        }
    )
    sb.table.return_value.upsert.return_value.execute.side_effect = failure
    with (
        patch("services.ai.accounting.get_supabase_thread_safe", return_value=sb),
        pytest.raises(APIError),
    ):
        record_native_usage(
            ExecutionScope("owner", conversation_id="conversation"),
            "rag_agent",
            "haiku",
            ExecutionResult("job", "text", None, None, None, "attempt"),
        )
    assert sb.table.return_value.upsert.call_count == 1
