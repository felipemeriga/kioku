import importlib.util
import json
from pathlib import Path

import httpx
import pytest

spec = importlib.util.spec_from_file_location(
    "lifecycle_accuracy", Path(__file__).parents[1] / "eval/lifecycle_accuracy.py"
)
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


@pytest.mark.parametrize("chat_status", [200, 503])
def test_blind_questions_and_owned_conversation_cleanup(chat_status):
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/api/conversations":
            return httpx.Response(200, json={"id": "isolated-test-conversation"})
        if request.url.path == "/api/chat":
            assert json.loads(request.content)["content"] == "What happened?"
            assert b"private-gold-answer" not in request.content
            return httpx.Response(
                chat_status, content=b'data: {"token":"A grounded answer."}\n\n'
            )
        assert request.method == "DELETE"
        assert request.url.path == "/api/conversations/isolated-test-conversation"
        return httpx.Response(200)

    with httpx.Client(
        base_url="https://example.test", transport=httpx.MockTransport(handler)
    ) as client:
        result = evaluation.run_case(
            client,
            {
                "id": "case",
                "question": "What happened?",
                "scope_folder_id": "authorized-scope",
                "expected_facts": ["private-gold-answer"],
            },
            model="test-model",
        )
    assert result["cleanup_ok"]
    assert requests[-1].method == "DELETE"
    assert "private-gold-answer" not in json.dumps(result)
    assert bool(result["errors"]) == (chat_status != 200)


def test_failed_cleanup_is_not_reported_as_success():
    def handler(request):
        if request.method == "DELETE":
            return httpx.Response(503)
        if request.url.path == "/api/conversations":
            return httpx.Response(200, json={"id": "isolated"})
        return httpx.Response(200, content=b'data: {"error":"generation_failed"}\n\n')

    with httpx.Client(
        base_url="https://example.test", transport=httpx.MockTransport(handler)
    ) as client:
        result = evaluation.run_case(
            client,
            {"id": "case", "question": "Question", "scope_folder_id": "scope"},
            model="test-model",
        )
    assert not result["cleanup_ok"]
    assert result["errors"] == ["generation_failed", "empty_answer"]


def test_terminal_publication_replaces_streamed_draft_like_the_ui():
    def handler(request):
        if request.method == "DELETE":
            return httpx.Response(200)
        if request.url.path == "/api/conversations":
            return httpx.Response(200, json={"id": "isolated"})
        return httpx.Response(
            200,
            content=(
                b'data: {"token":"Draft text"}\n\n'
                b'data: {"replace":"Published answer", "done":true}\n\n'
            ),
        )

    with httpx.Client(
        base_url="https://example.test", transport=httpx.MockTransport(handler)
    ) as client:
        result = evaluation.run_case(
            client,
            {"id": "case", "question": "Question", "scope_folder_id": "scope"},
            model="test-model",
        )
    assert result["answer"] == "Published answer"
    assert result["frames"][0]["token"] == "Draft text"
    assert result["cleanup_ok"]
