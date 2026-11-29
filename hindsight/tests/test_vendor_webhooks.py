import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from hindsight_api.engine.memory_engine import MemoryEngine
from hindsight_api.engine.retain import fact_storage


def test_no_subscribers_do_not_query_counts_for_every_fragment(monkeypatch):
    async def run():
        ops = SimpleNamespace(get_webhooks_for_dispatch=AsyncMock(return_value=[]))
        manager = SimpleNamespace(
            _global_webhooks=[],
            _backend=SimpleNamespace(ops=ops),
            fire_event_with_conn=AsyncMock(),
        )
        count = AsyncMock(
            side_effect=AssertionError("No receivers need a document count")
        )
        monkeypatch.setattr(fact_storage, "count_document_memory_units", count)
        callback = MemoryEngine._build_retain_outbox_callback(
            SimpleNamespace(_webhook_manager=manager),
            bank_id="pilot",
            operation_id=None,
            contents=[{"document_id": "shared"}] * 276,
            schema="hindsight",
        )
        await callback(object())
        assert ops.get_webhooks_for_dispatch.await_count == 1
        assert not manager.fire_event_with_conn.called

    asyncio.run(run())


def test_registered_receivers_preserve_per_content_events(monkeypatch):
    async def run():
        ops = SimpleNamespace(
            get_webhooks_for_dispatch=AsyncMock(return_value=[{"id": "receiver"}])
        )
        manager = SimpleNamespace(
            _global_webhooks=[],
            _backend=SimpleNamespace(ops=ops),
            fire_event_with_conn=AsyncMock(),
        )
        monkeypatch.setattr(
            fact_storage, "count_document_memory_units", AsyncMock(return_value=7)
        )
        callback = MemoryEngine._build_retain_outbox_callback(
            SimpleNamespace(_webhook_manager=manager),
            bank_id="pilot",
            operation_id=None,
            contents=[{"document_id": "shared"}] * 2,
            schema="hindsight",
        )
        await callback(object())
        assert manager.fire_event_with_conn.await_count == 2
        assert all(
            call.args[0].data.memory_unit_count == 7
            for call in manager.fire_event_with_conn.await_args_list
        )

    asyncio.run(run())


def test_retain_failure_never_logs_source_or_exception_secret(tmp_path):
    from unittest.mock import Mock
    from fastapi import HTTPException
    from patch_vendor import patch_http_errors
    import pytest

    fixture = tmp_path / "http.py"
    fixture.write_text("""def build():
    def retain(request):
        bank_id = "bank"
        try:
            raise ValueError("synthetic-private-value")
        except Exception as e:
            import traceback

            # Create a summary of the input for debugging
            logger.error(str(e) + str(request.items))
            raise HTTPException(status_code=500, detail=str(e))
    return retain
""")
    patch_http_errors(fixture)
    logger = Mock()
    namespace = {"logger": logger, "HTTPException": HTTPException}
    exec(compile(fixture.read_text(), str(fixture), "exec"), namespace)
    with pytest.raises(HTTPException) as failure:
        namespace["build"]()(SimpleNamespace(items=["synthetic-private-value"]))
    assert failure.value.status_code == 500
    assert failure.value.detail == {"code": "retain_failed", "error_type": "ValueError"}
    assert "synthetic-private-value" not in str(logger.mock_calls)


def test_original_timestamps_are_not_shifted_past_cutoff(tmp_path):
    from datetime import datetime, timedelta, timezone
    from patch_vendor import patch_original_timestamps
    from hindsight_api.engine.retain import fact_extraction
    from pathlib import Path

    source = Path(fact_extraction.__file__).read_text()
    fixture = tmp_path / "extraction.py"
    fixture.write_text(source)
    patch_original_timestamps(fixture)
    patch_original_timestamps(fixture)  # Safe to apply to an already patched image.
    start = fixture.read_text().index("def _add_temporal_offsets(")
    end = fixture.read_text().index("\ndef _apply_default_observation_scopes", start)
    namespace = {
        "__name__": fact_extraction.__name__,
        "__package__": fact_extraction.__package__,
        "ExtractedFactType": object,
        "RetainContent": object,
        "timedelta": timedelta,
        "SECONDS_PER_FACT": 0.01,
    }
    exec(compile(fixture.read_text()[start:end], str(fixture), "exec"), namespace)
    cutoff = datetime(2026, 11, 9, 23, 59, 59, 999000, tzinfo=timezone.utc)
    facts = [
        SimpleNamespace(
            metadata={}, mentioned_at=cutoff, occurred_start=None, occurred_end=None
        ),
        SimpleNamespace(
            metadata={
                "source_kind": "original",
                "source_recorded_at": cutoff.isoformat(),
            },
            mentioned_at=cutoff + timedelta(hours=1),
            occurred_start=None,
            occurred_end=None,
        ),
        SimpleNamespace(
            metadata={"source_kind": "journal"},
            mentioned_at=cutoff,
            occurred_start=None,
            occurred_end=None,
        ),
    ]
    namespace["_add_temporal_offsets"](facts, [])
    assert facts[1].mentioned_at == cutoff
    assert facts[2].mentioned_at == cutoff + timedelta(seconds=0.02)


def test_multiple_original_sources_fall_back_before_lossy_delta(tmp_path):
    from pathlib import Path
    import inspect
    from patch_vendor import patch_original_delta
    from hindsight_api.engine.retain import orchestrator

    fixture = tmp_path / "orchestrator.py"
    fixture.write_text(Path(orchestrator.__file__).read_text())
    patch_original_delta(fixture)
    patch_original_delta(fixture)
    source = fixture.read_text()
    start = source.index("async def _try_delta_retain(")
    end = source.index("\nasync def ", start + 1)
    namespace = {}
    exec(
        compile(
            "from __future__ import annotations\n" + source[start:end],
            str(fixture),
            "exec",
        ),
        namespace,
    )
    fn = namespace["_try_delta_retain"]
    args = {
        name: None
        for name, p in inspect.signature(fn).parameters.items()
        if p.default is inspect.Parameter.empty
    }
    args["contents"] = [
        SimpleNamespace(metadata={"source_kind": "original", "source_event_id": "a"}),
        SimpleNamespace(metadata={"source_kind": "original", "source_event_id": "b"}),
    ]
    # No pool/provider exists: the provenance guard must return before any DB work.
    assert asyncio.run(fn(**args)) is None
