"""Native per-job usage is a list-price equivalent, never API cash billing."""

from postgrest.exceptions import APIError

from db.client import get_supabase_thread_safe
from services.ai.client import ExecutionResult
from services.ai.scope import ExecutionScope


def is_deleted_usage_reference(exc: APIError, field: str) -> bool:
    # Only these optional links may disappear during conversation deletion.
    # Owner/auth failures and unrelated constraints must remain visible.
    return (
        field in {"conversation_id", "message_id"}
        and exc.code == "23503"
        and f'"tsukai_native_usage_{field}_fkey"' in (exc.message or "")
    )


def record_native_usage(
    scope: ExecutionScope,
    operation: str,
    model: str,
    result: ExecutionResult,
    *,
    source: str | None = None,
    outcome: str | None = None,
):
    usage = result.usage or {}
    row = {
        "job_id": result.job_id,
        "attempt_id": result.attempt_id or "unknown",
        "owner_id": scope.owner_id,
        "conversation_id": scope.conversation_id,
        "outcome": outcome,
        "operation": operation,
        "source": source or scope.caller,
        "model": model,
        "billing_mode": "subscription",
        "list_equivalent_usd": usage.get("list_equivalent_usd"),
        "complete": bool(usage.get("complete", False)),
        "usage": result.usage,
    }
    sb = get_supabase_thread_safe()
    try:
        sb.table("tsukai_native_usage").upsert(row, on_conflict="job_id,attempt_id").execute()
    except APIError as exc:
        if not row["conversation_id"] or not is_deleted_usage_reference(exc, "conversation_id"):
            raise
        # Match ON DELETE SET NULL even if deletion precedes this first insert.
        row = {**row, "conversation_id": None}
        sb.table("tsukai_native_usage").upsert(row, on_conflict="job_id,attempt_id").execute()


def record_job_usage(
    client,
    scope: ExecutionScope,
    operation: str,
    model: str,
    job_id: str,
    *,
    source: str | None = None,
):
    attempts = client.usage(job_id)["attempts"]
    for attempt in attempts:
        result = ExecutionResult(
            job_id,
            "",
            None,
            attempt.get("usage"),
            None,
            attempt["attempt_id"],
        )
        record_native_usage(
            scope,
            operation,
            attempt.get("model") or model,
            result,
            source=source,
            outcome=attempt.get("status"),
        )
    return attempts
