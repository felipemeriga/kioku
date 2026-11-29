"""One-off MPS acceleration with an ONNX alignment gate and resumable exact-text keys."""

import argparse
import hashlib
import json
import sqlite3
import time
from pathlib import Path

import numpy as np
import torch
from embedding_cache import MODEL_ID, MODEL_KEY, REVISION
from transformers import AutoModel, AutoTokenizer


def precompute(inputs, target, baseline, batch_size):
    if not torch.backends.mps.is_available():
        raise RuntimeError("This accelerator requires a local Apple GPU")
    torch.mps.set_per_process_memory_fraction(0.2)
    tokenizer = AutoTokenizer.from_pretrained(MODEL_ID, revision=REVISION)
    model = (
        AutoModel.from_pretrained(
            MODEL_ID, revision=REVISION, use_safetensors=True, dtype=torch.float16
        )
        .to("mps")
        .eval()
    )

    def encode(texts):
        tokens = tokenizer(
            texts, padding=True, truncation=True, max_length=512, return_tensors="pt"
        )
        tokens = {key: value.to("mps") for key, value in tokens.items()}
        with torch.inference_mode():
            hidden = model(**tokens).last_hidden_state.float()
            mask = tokens["attention_mask"].unsqueeze(-1).float()
            pooled = (hidden * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1e-9)
            vectors = torch.nn.functional.normalize(pooled, p=2, dim=1).cpu().numpy()
        if vectors.shape != (len(texts), 384) or not np.isfinite(vectors).all():
            raise ValueError("Accelerator returned invalid embeddings")
        return vectors

    reference = json.loads(baseline.read_text())
    measured = encode(reference["texts"])
    similarity = (measured * np.asarray(reference["vectors"])).sum(axis=1)
    alignment = {
        "samples": len(measured),
        "minimum_cosine": float(similarity.min()),
        "mean_cosine": float(similarity.mean()),
        "model": MODEL_KEY,
    }
    print(json.dumps({"phase": "alignment", **alignment}), flush=True)
    if similarity.min() < 0.999:
        raise ValueError(
            "GPU outputs are not sufficiently aligned with native ONNX embeddings"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(target)
    db.execute("CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS embeddings(hash TEXT PRIMARY KEY,vector BLOB)"
    )
    old = db.execute("SELECT value FROM metadata WHERE key='model'").fetchone()
    if old and old[0] != MODEL_KEY:
        raise ValueError("Refusing to mix models in the cache")
    db.execute("INSERT OR REPLACE INTO metadata VALUES('model',?)", (MODEL_KEY,))
    db.execute(
        "INSERT OR REPLACE INTO metadata VALUES('alignment',?)",
        (json.dumps(alignment),),
    )
    done = {row[0] for row in db.execute("SELECT hash FROM embeddings")}
    pending = []
    for line in inputs.open():
        row = json.loads(line)
        if hashlib.sha256(row["text"].encode()).hexdigest() != row["key"]:
            raise ValueError("Input text hash mismatch")
        if row["key"] not in done:
            pending.append(row)
    pending.sort(key=lambda row: len(row["text"]), reverse=True)
    start = time.monotonic()
    for offset in range(0, len(pending), batch_size):
        batch = pending[offset : offset + batch_size]
        vectors = encode([row["text"] for row in batch])
        db.executemany(
            "INSERT OR REPLACE INTO embeddings VALUES(?,?)",
            [
                (row["key"], np.asarray(vector, dtype="<f4").tobytes())
                for row, vector in zip(batch, vectors)
            ],
        )
        db.commit()
        if offset % (batch_size * 32) == 0:
            print(
                json.dumps(
                    {
                        "phase": "precompute",
                        "completed": offset + len(batch),
                        "total": len(pending),
                        "seconds": round(time.monotonic() - start, 2),
                    }
                ),
                flush=True,
            )
    count = db.execute("SELECT count(*) FROM embeddings").fetchone()[0]
    db.close()
    print(
        json.dumps(
            {
                "phase": "finished",
                "vectors": count,
                "seconds": round(time.monotonic() - start, 2),
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("inputs", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--batch-size", type=int, default=32)
    args = parser.parse_args()
    precompute(args.inputs, args.target, args.baseline, args.batch_size)
