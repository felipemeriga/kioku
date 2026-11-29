"""arq WorkerSettings and Redis connection wiring.

Run the worker with:
    uv run arq services.queue.settings.WorkerSettings

Env vars:
    REDIS_URL (default redis://localhost:6379/0)
    INGEST_WORKER_CONCURRENCY (default 3)
"""

from __future__ import annotations

import logging
import os

from arq import cron
from arq.connections import RedisSettings
from dotenv import load_dotenv

# Load .env so the arq worker process gets SUPABASE_URL, TSUKAI_URL,
# etc. uvicorn's main.py loads it too — this makes both entry points work.
load_dotenv()

from services.agent_evidence_jobs import (  # noqa: E402
    agent_evidence_maintenance,
    initialize_evidence_maintenance,
)
from services.hindsight_sync import hindsight_maintenance  # noqa: E402
from services.queue.tasks import (  # noqa: E402 — env must load before task imports
    embed_and_store_batch_task,
    embed_code_chunks_task,
    ingest_document_task,
    ingest_notion_page_task,
    notion_sync_task,
)

log = logging.getLogger(__name__)


def _redis_settings() -> RedisSettings:
    settings = RedisSettings.from_dsn(os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
    # arq defaults conn_timeout to 1s, and the worker's runtime reconnect path
    # (heart_beat → enqueue_job) has no retry around it — one slow TCP connect
    # on a loaded host kills the whole worker process. Be patient instead.
    settings.conn_timeout = 10
    settings.conn_retries = 5
    settings.conn_retry_delay = 2
    return settings


async def _reap_stale_jobs(ctx: dict) -> None:
    """On worker boot, fail jobs orphaned by a previous crash/downtime so the UI
    un-sticks and new syncs aren't blocked by zombie 'active' rows."""
    from db.client import get_supabase
    from services.queue.jobs import fail_stale_jobs

    try:
        reaped = fail_stale_jobs(get_supabase())
        if reaped:
            log.info("reaped %d stale ingestion job(s) at startup", reaped)
    except Exception:  # noqa: BLE001 — never block worker boot on this
        log.exception("stale-job reaper failed at startup")


async def _startup(ctx: dict) -> None:
    initialize_evidence_maintenance(ctx)
    await _reap_stale_jobs(ctx)


class WorkerSettings:
    """arq worker configuration. Discovered by `arq services.queue.settings.WorkerSettings`."""

    redis_settings = _redis_settings()
    functions = [
        embed_and_store_batch_task,
        embed_code_chunks_task,
        ingest_document_task,
        ingest_notion_page_task,
        notion_sync_task,
        agent_evidence_maintenance,
        hindsight_maintenance,
    ]
    on_startup = _startup
    # Also reap every 5 minutes so a job that goes stale while the worker is up
    # (no restart, no new enqueue) still self-heals.
    cron_jobs = [
        cron(hindsight_maintenance, second={15, 45}, run_at_startup=True, keep_result=0),
        cron(_reap_stale_jobs, minute=set(range(0, 60, 5)), run_at_startup=False),
        cron(
            agent_evidence_maintenance,
            second={0, 30},
            run_at_startup=True,
            # Use arq's schedule-specific identity. A fixed ID can retain a
            # failed-job result and suppress every subsequent repair sweep.
            keep_result=0,
        ),
    ]
    # Keep bulk indexing from saturating the database used by interactive reads.
    max_jobs: int = int(os.environ.get("INGEST_WORKER_CONCURRENCY", "3"))
    job_timeout: int = 60 * 60  # 1 hour hard cap per task
    keep_result: int = 60 * 60 * 24  # 24h result retention
