import os

import voyageai
from langsmith import traceable
from voyageai.error import InvalidRequestError

from services.query_cache import get_cached, set_cached


def get_voyage_client() -> voyageai.Client:
    return voyageai.Client(api_key=os.environ["VOYAGE_API_KEY"])


@traceable(name="embed_query", run_type="embedding")
def embed_query(text: str) -> list[float]:
    """Embed a single query string. Returns a 1024-dim vector.

    Query embeddings are cached in Redis (best-effort) so repeated questions and
    the per-variant search fan-out skip redundant Voyage calls.
    """
    cached = get_cached("voyage-3:query", text)
    if cached is not None:
        return cached
    client = get_voyage_client()
    result = client.embed([text], model="voyage-3", input_type="query")
    embedding = result.embeddings[0]
    set_cached("voyage-3:query", text, embedding)
    return embedding


@traceable(name="embed_document", run_type="embedding")
def embed_document(text: str) -> list[float]:
    """Embed a document chunk. Returns a 1024-dim vector."""
    client = get_voyage_client()
    result = client.embed([text], model="voyage-3", input_type="document")
    return result.embeddings[0]


def embed_batch(texts: list[str]) -> list[list[float]]:
    """Batch-embed up to 128 texts per Voyage API call. Returns one vector per input, in order."""
    if not texts:
        return []
    client = get_voyage_client()
    out: list[list[float]] = []
    batch_size = 128
    for i in range(0, len(texts), batch_size):
        batch = texts[i : i + batch_size]
        resp = client.embed(batch, model="voyage-3", input_type="document")
        out.extend(resp.embeddings)
    return out


# ── Code embeddings (voyage-code-3) ──────────────────────────────────
# Separate model, separate vector space: code vectors live in code_chunks
# and must never be compared against voyage-3 document vectors.

CODE_EMBEDDING_MODEL = "voyage-code-3"


@traceable(name="embed_code_query", run_type="embedding")
def embed_code_query(text: str) -> list[float]:
    """Embed a code-search query. Returns a 1024-dim vector (cached, best-effort)."""
    cached = get_cached("voyage-code-3:query", text)
    if cached is not None:
        return cached
    client = get_voyage_client()
    result = client.embed(
        [text], model=CODE_EMBEDDING_MODEL, input_type="query", output_dimension=1024
    )
    embedding = result.embeddings[0]
    set_cached("voyage-code-3:query", text, embedding)
    return embedding


def _embed_code_request(client: voyageai.Client, texts: list[str]) -> list[list[float]]:
    """Split token-budget rejections without changing order or hiding other errors."""
    try:
        return client.embed(
            texts, model=CODE_EMBEDDING_MODEL, input_type="document", output_dimension=1024
        ).embeddings
    except InvalidRequestError as exc:
        message = str(exc).lower()
        if len(texts) < 2 or not (
            "max allowed tokens per submitted batch" in message
            and "lower the number of tokens in the batch" in message
        ):
            raise
        midpoint = len(texts) // 2
        return _embed_code_request(client, texts[:midpoint]) + _embed_code_request(
            client, texts[midpoint:]
        )


def embed_code_batch(texts: list[str]) -> list[list[float]]:
    """Embed up to 128 code chunks, splitting batches rejected for token budget."""
    if not texts:
        return []
    client = get_voyage_client()
    out: list[list[float]] = []
    batch_size = 128
    for i in range(0, len(texts), batch_size):
        batch = texts[i : i + batch_size]
        out.extend(_embed_code_request(client, batch))
    return out
