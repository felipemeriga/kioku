import hashlib
import json
import sqlite3

import numpy as np
import pytest
from embedding_cache import MODEL_KEY, EmbeddingCache
from ingest_backfill import import_requests
from kioku_hindsight.temporal import strict_event_window, strict_source_cutoff


def test_original_batches_preserve_every_occurrence_and_replay_identity(tmp_path):
    path = tmp_path / "original-session-day.jsonl"
    rows = [
        {"content": "same text", "metadata": {"source_event_id": str(i)}}
        for i in range(7)
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    requests = list(import_requests([path], "original", batch_size=3))
    assert [len(items) for _, _, items in requests] == [3, 3, 1]
    assert len({doc for _, doc, _ in requests}) == 3
    assert [
        item["metadata"]["source_event_id"]
        for _, _, items in requests
        for item in items
    ] == [str(i) for i in range(7)]
    assert requests == list(import_requests([path], "original", batch_size=3))
    old_ids = {doc for _, doc, _ in requests}
    path.write_text(path.read_text() + json.dumps({"content": "new"}) + "\n")
    assert not old_ids.intersection(
        doc for _, doc, _ in import_requests([path], "original", batch_size=3)
    )


def test_source_cutoff_rejects_late_journal_revision_even_with_old_event():
    def record(kind, available):
        return {
            "type": "world",
            "occurred_start": "2026-11-01T00:00:00Z",
            "metadata": {
                "source_kind": kind,
                "source_available_at": available,
                "source_recorded_at": available,
            },
        }

    known = record("original", "2026-11-10T00:00:00Z")
    late = record("journal", "2026-11-25T00:00:00Z")
    unknown = record("other", "2026-11-01T00:00:00Z")
    result = strict_source_cutoff(
        {"results": [known, late, unknown, dict(known, type="observation")]},
        as_of="2026-11-20T00:00:00Z",
    )
    assert result["results"] == [known]
    with pytest.raises(ValueError):
        strict_source_cutoff({"results": []}, as_of="2026-11-20")


def test_raw_chunks_use_original_record_time_for_event_window():
    raw = {
        "type": "world",
        "metadata": {
            "source_kind": "original",
            "source_recorded_at": "2026-11-20T12:00:00Z",
        },
    }
    assert strict_event_window(
        {"results": [raw]}, start="2026-11-20T00:00:00Z", end="2026-11-20T23:59:59Z"
    )["results"] == [raw]


def make_cache(path, model=MODEL_KEY):
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT); CREATE TABLE embeddings(hash TEXT PRIMARY KEY,vector BLOB);"
    )
    db.execute("INSERT INTO metadata VALUES(?,?)", ("model", model))
    db.commit()
    db.close()
    return path


def test_cache_preserves_order_duplicates_and_prefix_identity(tmp_path):
    cache = EmbeddingCache(make_cache(tmp_path / "cache.sqlite"))
    calls = []

    def encode(texts):
        calls.append(texts)
        return [np.full(384, i + 1, dtype=np.float32) for i in range(len(texts))]

    cache.fallback = encode
    first = cache.encode(["passage: shared", "query: shared", "passage: shared"])
    assert calls == [["passage: shared", "query: shared"]]
    assert first[0] == first[2] != first[1]
    assert cache.encode(["query: shared", "passage: shared"]) == [first[1], first[0]]
    assert len(calls) == 1
    assert cache.misses == 2 and cache.hits == 2


def test_cache_rejects_wrong_model_and_corrupt_vectors(tmp_path):
    with pytest.raises(ValueError, match="fingerprint"):
        EmbeddingCache(make_cache(tmp_path / "wrong.sqlite", "different"))
    path = make_cache(tmp_path / "bad.sqlite")
    db = sqlite3.connect(path)
    db.execute(
        "INSERT INTO embeddings VALUES(?,?)",
        (hashlib.sha256(b"passage: x").hexdigest(), b"bad"),
    )
    db.commit()
    db.close()
    with pytest.raises(ValueError):
        EmbeddingCache(path).encode(["passage: x"])


@pytest.mark.parametrize("vectors", [[], [np.zeros(383)], [np.full(384, np.nan)]])
def test_fallback_never_commits_partial_or_invalid_embeddings(tmp_path, vectors):
    cache = EmbeddingCache(make_cache(tmp_path / "cache.sqlite"))
    cache.fallback = lambda texts: vectors
    with pytest.raises(ValueError):
        cache.encode(["passage: x"])
    assert cache.db.execute("SELECT count(*) FROM embeddings").fetchone()[0] == 0


def test_onnx_fallback_supplies_required_zero_token_types(tmp_path):
    from types import SimpleNamespace

    cache = EmbeddingCache(make_cache(tmp_path / "cache.sqlite"))

    class Session:
        def get_inputs(self):
            return [
                SimpleNamespace(name=name)
                for name in ["input_ids", "attention_mask", "token_type_ids"]
            ]

        def run(self, _, feed):
            assert set(feed) == {"input_ids", "attention_mask", "token_type_ids"}
            assert not feed["token_type_ids"].any()
            return [np.ones((1, 3, 384), dtype=np.float32)]

    cache.session = Session()
    cache.tokenizer = lambda *args, **kwargs: {
        "input_ids": np.ones((1, 3), dtype=np.int64),
        "attention_mask": np.ones((1, 3), dtype=np.int64),
    }
    vectors = cache.fallback(["query: example"])
    assert len(vectors) == 1
    assert np.isclose(np.linalg.norm(vectors[0]), 1)


def test_lost_or_transient_admission_replays_exact_same_source_identity(monkeypatch):
    import httpx
    from ingest_backfill import post_source

    monkeypatch.setattr("ingest_backfill.time.sleep", lambda delay: None)
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(503 if len(requests) < 3 else 200, json={"success": True})

    payload = {
        "items": [{"document_id": "immutable-source-hash", "content": "source"}],
        "async": False,
    }
    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://private"
    ) as client:
        assert post_source(client, "/memories", json=payload).json()["success"]
    assert requests == [payload, payload, payload]


def test_whitespace_only_original_fragments_have_a_reversible_wire_encoding():
    from ingest_backfill import wire_item

    content = "\n\t  \u2003\r\n"
    item = {
        "content": content,
        "metadata": {"char_start": "440", "char_length": str(len(content))},
    }
    encoded = wire_item(item)
    assert encoded["content"].strip()
    assert json.loads(encoded["content"]) == content
    assert encoded["metadata"]["source_content_encoding"] == "json-string"
    assert encoded["metadata"]["char_length"] == str(len(content))
    assert item["content"] == content
    ordinary = {"content": "ordinary original", "metadata": {}}
    assert wire_item(ordinary) is ordinary
