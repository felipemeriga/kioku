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


if __name__ == "__main__":
    spec = importlib.util.find_spec("hindsight_api")
    patch(Path(spec.submodule_search_locations[0]) / "engine/memory_engine.py")
