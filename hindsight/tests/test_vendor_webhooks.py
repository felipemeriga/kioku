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
