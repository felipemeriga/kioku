"""Isolated pilot entrypoint; production uses the existing backend router."""

import os

from fastapi import FastAPI
from routes.hindsight import router

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)
if os.getenv("KIOKU_EMBEDDING_CACHE"):
    from embedding_cache import router as embedding_router

    app.include_router(embedding_router)
