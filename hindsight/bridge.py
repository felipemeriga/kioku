"""Isolated pilot entrypoint; production uses the existing backend router."""

from fastapi import FastAPI
from routes.hindsight import router

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)
