import asyncio
import json

import httpx
import pytest
from kioku_hindsight.provider import KiokuSubscription
from pydantic import BaseModel, ValidationError


class Facts(BaseModel):
    facts: list[str]


def test_structured_output_bank_and_usage(monkeypatch):
    monkeypatch.setattr("kioku_hindsight.provider.get_current_bank_id", lambda: "pilot")

    async def run():
        provider = KiokuSubscription(
            provider="kioku",
            api_key="synthetic",
            base_url="http://bridge/",
            model="haiku",
        )
        await provider.client.aclose()

        def handle(request):
            body = json.loads(request.content)
            assert body["bank_id"] == "pilot"
            assert body["response_schema"] == Facts.model_json_schema()
            return httpx.Response(
                200,
                json={
                    "text": '{"facts":["known"]}',
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "cache_read_tokens": 3,
                        "cache_creation_tokens": 2,
                    },
                },
            )

        provider.client = httpx.AsyncClient(
            base_url="http://bridge/", transport=httpx.MockTransport(handle)
        )
        result = await provider.call(
            [{"role": "user", "content": "task"}], response_format=Facts
        )
        assert result.content.facts == ["known"]
        assert result.usage.total_tokens == 20
        assert result.usage.cached_tokens == 3
        raw = await provider.call(
            [{"role": "user", "content": "task"}],
            response_format=Facts,
            skip_validation=True,
        )
        assert raw.content == {"facts": ["known"]}
        await provider.cleanup()

    asyncio.run(run())


def test_missing_bank_refuses_generation(monkeypatch):
    monkeypatch.setattr("kioku_hindsight.provider.get_current_bank_id", lambda: None)

    async def run():
        provider = KiokuSubscription(
            provider="kioku",
            api_key="synthetic",
            base_url="http://bridge/",
            model="haiku",
        )
        with pytest.raises(PermissionError):
            await provider.call([])
        await provider.cleanup()

    asyncio.run(run())


@pytest.mark.parametrize(
    "status,text,error",
    [
        (503, "unavailable", httpx.HTTPStatusError),
        (200, "invalid JSON", ValidationError),
    ],
)
def test_failures_are_not_retried_or_returned_as_memories(
    monkeypatch, status, text, error
):
    monkeypatch.setattr("kioku_hindsight.provider.get_current_bank_id", lambda: "pilot")

    async def run():
        calls = []
        provider = KiokuSubscription(
            provider="kioku",
            api_key="synthetic",
            base_url="http://bridge/",
            model="haiku",
        )
        await provider.client.aclose()

        def handle(request):
            calls.append(request)
            return httpx.Response(status, json={"text": text})

        provider.client = httpx.AsyncClient(
            base_url="http://bridge/", transport=httpx.MockTransport(handle)
        )
        with pytest.raises(error):
            await provider.call(
                [{"role": "user", "content": "task"}], response_format=Facts
            )
        assert len(calls) == 1
        await provider.cleanup()

    asyncio.run(run())


def test_multiple_providers_share_one_subscription_slot(monkeypatch):
    monkeypatch.setattr("kioku_hindsight.provider.get_current_bank_id", lambda: "pilot")

    async def run():
        active = 0
        maximum = 0

        async def handle(request):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0.01)
            active -= 1
            return httpx.Response(200, json={"text": "ok"})

        providers = [
            KiokuSubscription(
                provider="kioku",
                api_key="synthetic",
                base_url="http://bridge",
                model="haiku",
            )
            for _ in range(2)
        ]
        for provider in providers:
            await provider.client.aclose()
            provider.client = httpx.AsyncClient(
                base_url="http://bridge/", transport=httpx.MockTransport(handle)
            )
        await asyncio.gather(*(provider.call([]) for provider in providers))
        assert maximum == 1
        for provider in providers:
            await provider.cleanup()

    asyncio.run(run())
