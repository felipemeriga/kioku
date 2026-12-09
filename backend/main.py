import asyncio
import logging
import os
import traceback
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from postgrest.exceptions import APIError

from db.client import get_supabase_thread_safe
from routes.agent_evidence import router as agent_evidence_router
from routes.api_keys import router as api_keys_router
from routes.briefing import router as briefing_router
from routes.chat import router as chat_router
from routes.cli import router as cli_router
from routes.context import router as context_router
from routes.conversations import router as conversations_router
from routes.documents import router as documents_router
from routes.drop import router as drop_router
from routes.evaluation import router as evaluation_router
from routes.folders import router as folders_router
from routes.hindsight import router as hindsight_router
from routes.ingestion_jobs import router as ingestion_jobs_router
from routes.learnings import router as learnings_router
from routes.mihari import router as mihari_router
from routes.notes import router as notes_router
from routes.notion import router as notion_router
from routes.remotes import router as remotes_router
from routes.reports import router as reports_router
from routes.retrieval_log import router as retrieval_log_router
from routes.usage import router as usage_router
from services.ai.chat import reconciliation_loop, revoked_cancellation_loop
from services.ai.consumption import consumption_loop
from services.ai.native_tools import NativeToolAuth, native_mcp
from services.ai.native_tools import router as native_tools_router
from services.logging_config import configure_transport_logging
from services.notion_sync.sync_engine import sync_loop

load_dotenv()
configure_transport_logging()


def notion_scheduler_enabled() -> bool:
    return os.getenv("KIOKU_NOTION_SCHEDULER_ENABLED", "true").lower() not in {"0", "false", "no"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = [
        asyncio.create_task(reconciliation_loop()),
        asyncio.create_task(revoked_cancellation_loop()),
        asyncio.create_task(consumption_loop()),
    ]
    if notion_scheduler_enabled():
        tasks.append(asyncio.create_task(sync_loop(get_supabase_thread_safe)))
    try:
        async with native_mcp.session_manager.run():
            yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Kioku API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(conversations_router)
app.include_router(chat_router)
app.include_router(native_tools_router)
app.mount("/internal/tsukai/mcp", NativeToolAuth(native_mcp.streamable_http_app()))
app.include_router(documents_router)
app.include_router(folders_router)
app.include_router(api_keys_router)
app.include_router(drop_router)
app.include_router(evaluation_router)
app.include_router(notes_router)
app.include_router(context_router)
app.include_router(notion_router)
app.include_router(ingestion_jobs_router)
app.include_router(hindsight_router)
app.include_router(learnings_router)
app.include_router(reports_router)
app.include_router(briefing_router)
app.include_router(cli_router)
app.include_router(agent_evidence_router)
app.include_router(retrieval_log_router)
app.include_router(usage_router)
app.include_router(remotes_router)
app.include_router(mihari_router, prefix="/api/mihari")
# Compatibility for installed CLI clients; new clients use /api/mihari.
app.include_router(mihari_router, prefix="/api/watcher", include_in_schema=False)


log = logging.getLogger("kioku")


@app.exception_handler(APIError)
async def postgrest_exception_handler(request: Request, exc: APIError):
    code = str(exc.code)
    if code not in {"502", "503", "504", "520", "521", "522", "523", "524"}:
        raise exc
    log.warning("database gateway unavailable method=%s status=%s", request.method, code)
    return JSONResponse(status_code=503, content={"detail": "Database temporarily unavailable"})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Return JSON with {detail} on unhandled exceptions so the frontend's
    ApiError.userMessage extraction has something to work with. Without
    this, Starlette responds with an HTML error page + a Content-Type of
    text/html — the frontend then shows a generic 'server hit an error'
    instead of the real cause.

    Logs the full traceback server-side so operators can still debug.
    """
    log.error(
        "unhandled exception on %s %s: %s\n%s",
        request.method,
        request.url.path,
        exc,
        traceback.format_exc(),
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": f"{type(exc).__name__}: {exc}",
        },
    )


@app.get("/api/health")
async def health():
    return {"status": "ok"}
