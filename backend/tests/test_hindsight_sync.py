from unittest.mock import Mock

import httpx
import pytest

from services import hindsight_sync as sync


def response(http_status=200, **body):
    return httpx.Response(
        http_status, json=body, request=httpx.Request("GET", "http://memory/test")
    )


@pytest.fixture
def job(monkeypatch):
    monkeypatch.setattr(sync, "ensure_bank", Mock())
    monkeypatch.setattr(sync, "bank_name", lambda *args: "test-bank")
    monkeypatch.setattr(sync, "update", Mock())
    monkeypatch.setattr(sync, "journal_item", Mock(return_value={"content": "source"}))
    monkeypatch.setattr(sync, "retire_journal_versions", Mock())
    return dict(
        id="job",
        user_id="owner",
        folder_id="repo",
        source_kind="journal",
        source_identity="2026-11-29",
        source_sha="a" * 64,
        document_ids=[],
        operation_id=None,
        source_parser_version=1,
    )


@pytest.mark.parametrize("missing_status", [404, 200])
def test_admission_intent_is_saved_before_native_post_and_lost_ack_reuses_identity(
    job, monkeypatch, missing_status
):
    client = Mock()
    client.get.return_value = response(missing_status, status="not_found")
    calls = []
    sync.update.side_effect = lambda *args, **kwargs: calls.append(kwargs)

    def post(*args, **kwargs):
        assert calls[-1]["operation_id"] == kwargs["json"]["operation_id"]
        assert calls[-1]["document_ids"] == [kwargs["json"]["items"][0]["document_id"]]
        return response(operation_id=kwargs["json"]["operation_id"])

    client.post.side_effect = post
    monkeypatch.setattr(sync, "client", lambda: client)
    sync.process_job(Mock(), job)
    identity = client.post.call_args.kwargs["json"]["operation_id"]
    sync.process_job(Mock(), dict(job, operation_id=identity))
    assert client.post.call_args.kwargs["json"]["operation_id"] == identity


def test_completed_journal_rechecks_current_source_and_retires_previous_revisions(job, monkeypatch):
    client = Mock()
    client.get.return_value = response(status="completed")
    monkeypatch.setattr(sync, "client", lambda: client)
    sync.process_job(Mock(), job)
    assert sync.journal_item.call_count == 2
    sync.retire_journal_versions.assert_called_once()
    assert sync.update.call_args.kwargs["status"] == "completed"
    client.post.assert_not_called()


def test_source_changed_during_extraction_is_cancelled_and_deleted(job, monkeypatch):
    client = Mock()
    client.get.return_value = response(status="completed")
    client.delete.return_value = response()
    monkeypatch.setattr(sync, "client", lambda: client)
    sync.journal_item.side_effect = [{"content": "old"}, None]
    sync.process_job(Mock(), job)
    assert sync.update.call_args.kwargs["status"] == "obsolete"
    assert len(client.delete.call_args_list) == 2
    sync.retire_journal_versions.assert_not_called()


def test_obsolete_source_does_not_retry_failed_operation(job, monkeypatch):
    client = Mock()
    client.delete.return_value = response(409)
    monkeypatch.setattr(sync, "client", lambda: client)
    sync.journal_item.return_value = None
    sync.process_job(Mock(), dict(job, operation_id="old-operation"))
    client.post.assert_not_called()
    assert sync.update.call_args.kwargs["status"] == "obsolete"


def test_async_failure_retries_native_identity_instead_of_creating_a_second_operation(
    job, monkeypatch
):
    client = Mock()
    client.get.return_value = response(status="failed")
    client.post.return_value = response()
    monkeypatch.setattr(sync, "client", lambda: client)
    sync.process_job(Mock(), dict(job, operation_id="existing"))
    assert client.post.call_args.args[0].endswith("/operations/existing/retry")
    assert "operation_id" not in client.post.call_args.kwargs


def test_daily_payload_preserves_every_entry_and_deduplicates_only_identical_session_summaries():
    entries = [
        dict(
            agent="codex",
            session_id="native",
            summary="Shared summary",
            entry_id=str(i),
            captured_at=f"2026-11-29T12:0{i}:00Z",
            title="Title",
            body=f"Unique body {i}",
        )
        for i in range(3)
    ]
    entries.append(dict(entries[0], entry_id="other-host", session_id="other-native"))
    content = sync.journal_content(entries)
    assert content.count("Summary: Shared summary") == 2
    assert content.count("Journal entry ") == 4
    for entry in entries:
        assert f"Journal entry {entry['entry_id']};" in content
        assert entry["body"] in content


@pytest.mark.parametrize("status", [200, 404])
def test_bank_probe_uses_supported_config_endpoint(monkeypatch, status):
    client = Mock()
    client.get.return_value = response(status)
    client.put.return_value = response()
    monkeypatch.setattr(sync, "client", lambda: client)
    sync.ensure_bank("test-bank", "journal")
    client.get.assert_called_once_with("/v1/default/banks/test-bank/config")
    assert client.put.call_count == (1 if status == 404 else 0)


def test_bank_creation_has_a_background_write_deadline(monkeypatch):
    client = Mock()
    client.get.return_value = response(404)
    client.put.return_value = response()
    monkeypatch.setattr(sync, "client", lambda: client)
    sync.ensure_bank("new-bank", "original")
    assert client.put.call_args.kwargs["timeout"] == 120


@pytest.mark.parametrize(
    "first_attempt",
    [
        httpx.ReadTimeout("lost acknowledgement"),
        response(500, detail={"code": "retain_failed", "error_type": "TimeoutError"}),
    ],
)
def test_original_batch_upgrade_preserves_progress_and_retries_same_document(
    job, monkeypatch, first_attempt
):
    legacy_document = f"kioku-object-session-{job['source_sha']}-v1-b2048-p0"
    job.update(
        source_kind="original",
        session_id="session",
        next_part=1,
        document_ids=[legacy_document],
    )
    items = [{"content": str(index)} for index in range(2177)]
    monkeypatch.setattr(sync, "original_items", Mock(return_value=items))
    client = Mock()
    client.post.side_effect = [
        first_attempt,
        response(success=True, items_count=128),
    ]
    monkeypatch.setattr(sync, "client", lambda: client)
    sb = Mock()
    scoped_session = sb.table.return_value.select.return_value.eq.return_value.eq.return_value
    live_session = scoped_session.is_.return_value.limit.return_value
    live_session.execute.return_value.data = [{"id": "session"}]

    with pytest.raises(httpx.ReadTimeout):
        sync.process_job(sb, job)

    checkpoint = sync.update.call_args.kwargs
    assert checkpoint["next_part"] == 16
    assert checkpoint["document_ids"][0] == legacy_document
    sync.process_job(sb, dict(job, **checkpoint))

    first, retry = [call.kwargs["json"]["items"] for call in client.post.call_args_list]
    assert first == retry
    assert [item["content"] for item in first] == [str(index) for index in range(2048, 2176)]
    assert first[0]["document_id"].endswith("-b128-p16")
    assert sync.update.call_args.kwargs["next_part"] == 17
    assert sync.update.call_args.kwargs["status"] == "processing"
