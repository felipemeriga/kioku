import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import ValidationError, validate

from routes.hindsight import router
from services.ai.contracts import completion_schema, completion_text
from services.ai.scope import current_scope

OWNER = "00000000-0000-0000-0000-000000000001"
FOLDER = "00000000-0000-0000-0000-000000000002"


@pytest.mark.parametrize("operation", ["hindsight_memory", "eval_judge"])
def test_nested_pydantic_schema_references_survive_completion_envelope(operation):
    schema = {
        "type": "object",
        "properties": {"fact": {"$ref": "#/$defs/Fact"}},
        "required": ["fact"],
        "$defs": {
            "Fact": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            }
        },
    }
    envelope = {
        "schema_version": 1,
        "outcome": "completed",
        "data": {"value": {"fact": {"text": "grounded"}}},
        "missing_inputs": [],
        "failure": None,
        "warnings": [],
    }
    wire_schema = completion_schema(operation, judge_schema=schema)
    validate(envelope, wire_schema)
    assert json.loads(completion_text(operation, envelope, judge_schema=schema)) == {
        "fact": {"text": "grounded"},
    }
    envelope["data"]["value"]["fact"]["text"] = 123
    with pytest.raises(ValidationError):
        validate(envelope, wire_schema)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("HINDSIGHT_BRIDGE_TOKEN", "test-only-bridge")
    monkeypatch.setenv(
        "HINDSIGHT_BANK_SCOPES",
        json.dumps(
            {
                "pilot": {"owner_id": OWNER, "folder_ids": [FOLDER]},
            }
        ),
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.mark.parametrize(
    "token,bank,status",
    [
        (None, "pilot", 401),
        ("wrong", "pilot", 401),
        ("test-only-bridge", "other-tenant", 403),
    ],
)
def test_unknown_bank_and_invalid_token_cannot_generate(client, token, bank, status):
    with patch("routes.hindsight.native_completion") as generate:
        response = client.post(
            "/internal/hindsight/completion",
            headers={
                "Authorization": f"Bearer {token}",
            },
            json={"bank_id": bank, "messages": [{"role": "user", "content": "task"}]},
        )
    assert response.status_code == status
    generate.assert_not_called()


def test_bank_grant_binds_owner_folder_schema_and_subscription(client):
    def generate(**kwargs):
        assert current_scope().owner_id == OWNER
        assert current_scope().folder_ids == (FOLDER,)
        assert kwargs["operation"] == "hindsight_memory"
        assert kwargs["judge_schema"] == {"type": "object"}
        assert kwargs["tools"] is None
        assert "Extract every dated decision." in kwargs["system"]
        assert all(message["role"] != "system" for message in kwargs["messages"])
        return SimpleNamespace(
            content=[SimpleNamespace(text='{"facts":[]}')],
            execution=SimpleNamespace(usage=None),
            id="native-job",
        )

    with patch("routes.hindsight.native_completion", side_effect=generate):
        response = client.post(
            "/internal/hindsight/completion",
            headers={
                "Authorization": "Bearer test-only-bridge",
            },
            json={
                "bank_id": "pilot",
                "messages": [
                    {"role": "system", "content": "Extract every dated decision."},
                    {"role": "user", "content": "task"},
                ],
                "response_schema": {"type": "object"},
            },
        )
    assert response.status_code == 200
    assert response.json()["job_id"] == "native-job"
    assert current_scope() is None


def test_caller_cannot_supply_owner_or_model(client):
    response = client.post(
        "/internal/hindsight/completion",
        headers={
            "Authorization": "Bearer test-only-bridge",
        },
        json={
            "bank_id": "pilot",
            "messages": [{"role": "user", "content": "task"}],
            "owner_id": OWNER,
            "model": "another-model",
        },
    )
    assert response.status_code == 422
