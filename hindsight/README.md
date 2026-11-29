# Hindsight pilot and complete source backfills

This isolated service uses Hindsight 1.3.0, the existing Supabase project in a separate `hindsight` schema, and Kioku's scoped Tsukai subscription bridge. It does not change the production chat/MCP retrieval path. Originals remain authoritative in Kioku Storage and its existing evidence viewer.

## Source contract

Run `backfill.py snapshot --owner OWNER --folder FOLDER --directory /backfill` in the bridge image with the backend environment. The snapshot paginates the authorized folder's sessions, committed archive objects and journals. Stored evidence is decoded using Kioku's native gzip contract before SHA-256 verification. Identical objects are downloaded once, but every source occurrence remains represented.

Run `prepare_backfill.py /backfill` in the bridge image with the shared tokenizer cache. It parses native records, retains complete displayable original text, splits it into bounded E5 input fragments and preserves each occurrence's event ID, role, timestamp, attachment references and original evidence URL. Structural records stay archived and counted; they are not conversational text. Upstream truncation is explicit metadata, not repaired by inference. Attachments are preserved, not automatically OCRed by this text pilot.

Run `annotate_backfill.py /backfill` with the backend environment when source truncation comes from the canonical event index. Then run `audit_backfill.py /backfill`: it rechecks every object and plan hash, concatenates every content event's fragments, verifies its original body hash, checks part ordering and checks every journal entry. A successful source audit is independent of inference quality.

## Admission and recovery

`ingest_backfill.py /backfill journal` imports attributed daily journals into `c360-lead` using deterministic asynchronous operation IDs. `ingest_backfill.py /backfill original` imports all original text into `c360-lead-originals` using native `chunks` mode: no LLM extraction of raw tool logs. These separate banks keep original code/tool output from overwhelming enriched journal recall.

Original requests use bounded synchronous batches because Hindsight rejects repeated document IDs in async admission. The batch size is part of the document identity. A SQLite checkpoint marks a batch complete only after the native service acknowledges every item; interrupted batches can be replayed against that exact source hash. Journals poll their durable native operations until terminal success. Never infer completion from admission or process existence.

During bulk admission, new derived journal observations are paused. Journal fact extraction, entity resolution and native graph links still run. Restore journal `enable_observations=true` after source admission; consolidation is a separate derived-data process, not proof that source ingestion completed. Originals keep observations disabled.

## Exact-model bulk acceleration

The optional private bridge cache avoids recomputing identical E5 inputs. It stores only vectors keyed by SHA-256 of the exact already-prefixed input. Occurrences and source timestamps are never deduplicated. The model/revision/pooling/dimension fingerprint must match. Cache misses run the same pinned float ONNX model locally; there is no external embedding API fallback.

`precompute_embeddings.py INPUTS CACHE ONNX_BASELINE` can accelerate the unique inputs on a Mac GPU. It refuses to build the cache unless its outputs align with native ONNX at minimum cosine 0.999 on the supplied baseline. `INPUTS` must be generated using Hindsight's actual chunking and `describe_placeholders` paths, including the `passage: ` prefix. The cache and input files contain private data and belong outside the repository.

For bulk import, configure Hindsight's official TEI provider to the private bridge's `/embedding-cache` route. Query and passage prefixes must retain their trailing spaces. Mount the shared model cache and the private SQLite cache in the bridge. Return to native ONNX after bulk import when desired. The production backend never mounts this temporary cache router.

## Retrieval validation

Run the focused local tests with `PYTHONPATH=backend:hindsight pytest hindsight/tests backend/tests/test_hindsight_bridge.py` and Ruff over the changed paths. `evaluate_backfill.py /backfill hindsight/eval/c360-lead-cases.json` exercises real, source-backed questions. Its source-hit score measures retrieved evidence, **not** factual answer accuracy or a public benchmark score.

`KiokuMemoryClient` enforces requested event windows and source knowledge cutoffs after native recall. Hindsight's native temporal window ranks candidates and is not itself a hard cutoff. Journals use the availability time of the retained version; original records use their recorded timestamps. Unknown provenance, observations and unfiltered expansions fail closed under a historical source cutoff. Empty filtered candidates do not establish that an approach was never attempted.

Browser validation must follow a retained original's `evidence_url` in an authenticated isolated Chrome and wait for the actual source window, not merely the viewer shell. A working viewer does not prove the pilot is wired into production chat.
