"""Official Hindsight provider interface, using Kioku's scoped subscription bridge."""

import asyncio
import json
from contextlib import asynccontextmanager
from weakref import WeakKeyDictionary

import httpx
from hindsight_api.engine.llm_interface import LLMInterface
from hindsight_api.engine.response_models import LLMCallResult, TokenUsage
from hindsight_api.schema_context import get_current_bank_id

_slots = WeakKeyDictionary()


def generation_slot():
    loop = asyncio.get_running_loop()
    if loop not in _slots:
        _slots[loop] = asyncio.Semaphore(1)
    return _slots[loop]


@asynccontextmanager
async def _attempt():
    yield


class KiokuSubscription(LLMInterface):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if not self.base_url or not self.api_key:
            raise ValueError("Kioku bridge URL and credential are required")
        self.client = httpx.AsyncClient(
            base_url=self.base_url.rstrip("/") + "/",
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=self.timeout or 900,
        )

    async def verify_connection(self):
        response = await self.client.get("ready")
        response.raise_for_status()
        if response.json() != {"transport": "tsukai", "api_fallback": False}:
            raise RuntimeError("Bridge does not guarantee subscription-only execution")

    async def call(
        self,
        messages,
        response_format=None,
        max_completion_tokens=None,
        temperature=None,
        scope="memory",
        max_retries=10,
        initial_backoff=1.0,
        max_backoff=60.0,
        skip_validation=False,
        strict_schema=False,
        cached_prefix=None,
        attempt_context=None,
    ):
        bank_id = get_current_bank_id()
        if not bank_id:
            raise PermissionError("Subscription generation requires a memory bank")
        # Do not retry a POST here: Tsukai owns durable inference and its retries.
        # One Hindsight inference at a time leaves capacity for interactive chat.
        async with generation_slot(), (attempt_context or _attempt)():
            response = await self.client.post(
                "completion",
                json={
                    "bank_id": bank_id,
                    "messages": messages,
                    "response_schema": response_format.model_json_schema()
                    if response_format
                    else None,
                    "max_tokens": max_completion_tokens or 8192,
                },
            )
            response.raise_for_status()
            payload = response.json()
        text = payload["text"]
        if response_format is None:
            content = text
        elif skip_validation:
            content = json.loads(text)
        else:
            content = response_format.model_validate_json(text)
        native_usage = payload.get("usage") or {}
        cached = native_usage.get("cache_read_tokens", 0)
        inputs = (
            native_usage.get("input_tokens", 0)
            + cached
            + native_usage.get("cache_creation_tokens", 0)
        )
        outputs = native_usage.get("output_tokens", 0)
        return LLMCallResult(
            content=content,
            usage=TokenUsage(
                input_tokens=inputs,
                output_tokens=outputs,
                total_tokens=inputs + outputs,
                cached_tokens=cached,
            ),
        )

    async def cleanup(self):
        await self.client.aclose()
