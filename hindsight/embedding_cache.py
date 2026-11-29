"""Temporary private TEI-compatible cache for the bulk import; no external model API."""

import hashlib
import os
import sqlite3
import threading
from pathlib import Path

import numpy as np
from fastapi import APIRouter
from pydantic import BaseModel, Field

MODEL_ID = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
MODEL_KEY = f"{MODEL_ID}@{REVISION}:mean:normalized:384"
router = APIRouter(prefix="/embedding-cache", include_in_schema=False)


class Inputs(BaseModel):
    inputs: list[str] = Field(min_length=1, max_length=128)


class EmbeddingCache:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        row = self.db.execute("SELECT value FROM metadata WHERE key='model'").fetchone()
        if not row or row[0] != MODEL_KEY:
            raise ValueError("Embedding cache model fingerprint does not match")
        self.lock = threading.Lock()
        self.session = None
        self.tokenizer = None
        self.hits = 0
        self.misses = 0

    def fallback(self, texts):
        if self.session is None:
            import onnxruntime as ort
            from transformers import AutoTokenizer

            home = (
                Path(
                    "/root/.cache/huggingface/hub/models--intfloat--multilingual-e5-small/snapshots"
                )
                / REVISION
            )
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            options.enable_cpu_mem_arena = False
            self.session = ort.InferenceSession(
                str(home / "onnx/model.onnx"),
                options,
                providers=["CPUExecutionProvider"],
            )
            self.tokenizer = AutoTokenizer.from_pretrained(
                MODEL_ID, revision=REVISION, local_files_only=True
            )
        vectors = []
        for offset in range(0, len(texts), 1):
            tokens = self.tokenizer(
                texts[offset : offset + 1],
                padding=True,
                truncation=True,
                max_length=512,
                return_tensors="np",
            )
            names = {entry.name for entry in self.session.get_inputs()}
            if "token_type_ids" in names and "token_type_ids" not in tokens:
                tokens["token_type_ids"] = np.zeros_like(tokens["input_ids"])
            hidden = self.session.run(
                None, {key: value for key, value in tokens.items() if key in names}
            )[0]
            mask = tokens["attention_mask"].astype(np.float32)[..., None]
            pooled = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
            pooled /= np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)
            vectors.extend(pooled)
        return vectors

    def encode(self, texts):
        with self.lock:
            keys = [hashlib.sha256(text.encode()).hexdigest() for text in texts]
            found = {}
            for key in dict.fromkeys(keys):
                row = self.db.execute(
                    "SELECT vector FROM embeddings WHERE hash=?", (key,)
                ).fetchone()
                if row:
                    vector = np.frombuffer(row[0], dtype="<f4")
                    if len(vector) != 384 or not np.isfinite(vector).all():
                        raise ValueError("Invalid cached vector")
                    found[key] = vector
            missing = {key: text for key, text in zip(keys, texts) if key not in found}
            if missing:
                computed = self.fallback(list(missing.values()))
                if len(computed) != len(missing):
                    raise ValueError("Embedding fallback omitted inputs")
                for vector in computed:
                    if np.shape(vector) != (384,) or not np.isfinite(vector).all():
                        raise ValueError("Invalid fallback vector")
                for key, vector in zip(missing, computed):
                    found[key] = vector
                    self.db.execute(
                        "INSERT OR REPLACE INTO embeddings VALUES(?,?)",
                        (key, np.asarray(vector, dtype="<f4").tobytes()),
                    )
                self.db.commit()
            self.hits += sum(key not in missing for key in keys)
            self.misses += len(missing)
            return [found[key].tolist() for key in keys]


_cache = None
_initialization = threading.Lock()


def cache():
    global _cache
    with _initialization:
        if _cache is None:
            _cache = EmbeddingCache(os.environ["KIOKU_EMBEDDING_CACHE"])
    return _cache


@router.get("/info")
def info():
    state = cache()
    return {
        "model_id": MODEL_ID,
        "dimension": 384,
        "hits": state.hits,
        "misses": state.misses,
    }


@router.post("/embed")
def embed(body: Inputs):
    return cache().encode(body.inputs)
