"""Pinned no-subscriber fast path; retains webhook semantics when receivers exist."""

import importlib.util
from pathlib import Path


def patch(path):
    source = path.read_text()
    anchor = """            resolved_schema = schema or _current_schema.get()
            for data in event_data:"""
    replacement = """            resolved_schema = schema or _current_schema.get()
            # Kioku bulk import: no subscribers means no event count/delivery work.
            # Recheck inside each transaction so a newly registered receiver is seen.
            if not webhook_manager._global_webhooks:
                from ..webhooks.manager import _fq_table as _webhook_table
                receivers = await webhook_manager._backend.ops.get_webhooks_for_dispatch(
                    conn, _webhook_table("webhooks", resolved_schema), bank_id
                )
                if not receivers:
                    return
            for data in event_data:"""
    if replacement in source:
        return
    if source.count(anchor) != 1:
        raise RuntimeError("Pinned Hindsight webhook patch no longer matches")
    path.write_text(source.replace(anchor, replacement))


def patch_http_errors(path):
    source = path.read_text()
    start = source.index(
        "            import traceback\n\n            # Create a summary of the input for debugging\n"
    )
    end_marker = "            raise HTTPException(status_code=500, detail=str(e))"
    end = source.index(end_marker, start) + len(end_marker)
    safe = """            # Kioku originals can contain credentials: never dump source input or
            # exception bodies into service logs or HTTP responses.
            logger.error("Retain failed bank=%s code=%s items=%s", bank_id,
                         type(e).__name__, len(request.items))
            raise HTTPException(status_code=500, detail={"code": "retain_failed",
                                                        "error_type": type(e).__name__})"""
    path.write_text(source[:start] + safe + source[end:])


def patch_original_timestamps(path):
    source = path.read_text()
    anchor = """    for i, fact in enumerate(facts):
        # Use absolute position across all facts"""
    replacement = """    for i, fact in enumerate(facts):
        # Kioku originals already carry exact source timestamps. Artificial ordering
        # offsets can push an original beyond an as-of cutoff; provenance supplies order.
        if (fact.metadata or {}).get("source_kind") == "original":
            recorded_at = fact.metadata.get("source_recorded_at")
            if recorded_at:
                fact.mentioned_at = parse_datetime_flexible(recorded_at)
            continue
        # Use absolute position across all facts"""
    if replacement in source:
        return
    if source.count(anchor) != 1:
        raise RuntimeError("Pinned Hindsight timestamp patch no longer matches")
    path.write_text(source.replace(anchor, replacement))


def patch_original_delta(path):
    source = path.read_text()
    anchor = "    # Delta RUNS for a store-owned (PG-free) bank."
    replacement = """    # Kioku original batches carry distinct per-record metadata and timestamps.
    # The vendor delta helper copies the first content's provenance to every
    # changed chunk. Full retain preserves each original's own source identity.
    if len(contents) > 1 and any(
        (content.metadata or {}).get("source_kind") == "original" for content in contents
    ):
        return None
    # Delta RUNS for a store-owned (PG-free) bank."""
    if replacement in source:
        return
    if source.count(anchor) != 1:
        raise RuntimeError("Pinned Hindsight original delta patch no longer matches")
    path.write_text(source.replace(anchor, replacement))


def patch_temporal_neighbor_batches(path):
    source = path.read_text()
    anchor = "            TEMPORAL_LATERAL_BATCH = 500"
    replacement = """            # Bound each database command while keeping the same neighbors per unit.
            TEMPORAL_LATERAL_BATCH = 32"""
    if replacement in source:
        return
    if source.count(anchor) != 1:
        raise RuntimeError("Pinned Hindsight temporal batch patch no longer matches")
    path.write_text(source.replace(anchor, replacement))


if __name__ == "__main__":
    spec = importlib.util.find_spec("hindsight_api")
    root = Path(spec.submodule_search_locations[0])
    patch(root / "engine/memory_engine.py")
    patch_original_timestamps(root / "engine/retain/fact_extraction.py")
    patch_original_delta(root / "engine/retain/orchestrator.py")
    patch_temporal_neighbor_batches(root / "engine/memories/pg/links.py")
    http = root / "api/http.py"
    if "# Kioku originals can contain credentials:" not in http.read_text():
        patch_http_errors(http)
