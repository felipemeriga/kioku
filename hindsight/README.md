# Hindsight pilot and complete source backfills

This isolated service uses Hindsight 1.3.0, the existing Supabase project in a separate `hindsight` schema, and Kioku's scoped Tsukai subscription bridge. When enabled, source-grounded semantic recall is shared by chat, MCP and repository History; document/code RAG and dated activity browsing retain their existing paths. Originals remain authoritative in Kioku Storage and its existing evidence viewer.

## Source contract

Run `backfill.py snapshot --owner OWNER --folder FOLDER --directory /backfill` in the bridge image with the backend environment. The snapshot paginates the authorized folder's sessions, committed archive objects and journals. Stored evidence is decoded using Kioku's native gzip contract before SHA-256 verification. Identical objects are downloaded once, but every source occurrence remains represented.

Run `prepare_backfill.py /backfill` in the bridge image with the shared tokenizer cache. It parses native records, retains complete displayable original text, splits it into bounded E5 input fragments and preserves each occurrence's event ID, role, timestamp, attachment references and original evidence URL. Structural records stay archived and counted; they are not conversational text. Whitespace-only fragments use reversible JSON-string transport because Hindsight rejects blank content; source characters and canonical evidence offsets remain unchanged. Upstream truncation is explicit metadata, not repaired by inference. Attachments are preserved, not automatically OCRed by this text pilot.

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

## Kioku integration and continuous updates

Set `HINDSIGHT_URL` and `HINDSIGHT_API_KEY` on backend, MCP and worker. Optional `HINDSIGHT_FOLDER_BANKS` maps an existing repository to imported banks; new repositories receive owner/folder UUID bank names. The backend subscription bridge validates actual repository ownership. Its token and bank grants are separate from public MCP credentials.

Apply the Hindsight source-outbox and journal-coalescing migrations before enabling the worker. New journal revisions and indexed original segments enqueue durable source jobs. The existing worker admits bounded batches, resumes stable operation identities, retires superseded journals and purges deleted sources. A two-minute journal quiet window coalesces rapid revisions; original admission has an independent worker lane. Identical session summaries are sent once per daily payload while every journal entry body remains present. Run `backend/tests/hindsight/source_outbox.sql` manually to exercise the PostgreSQL lifecycle inside a rollback transaction. Register imported source checkpoints only after native acknowledgments; admission alone is not completion.

Repository History offers **Meaning** search; Status displays the canonical source inventory and a **Sync memory** action. MCP uses `search_agent_history(strategy="semantic")` and expands its signed references through `read_agent_evidence`. Native candidates never override current owner, hash, parser revision, character range or timestamp checks. Journal reports remain attributed hints. Historical `as_of` queries search originals instead of revisable journal summaries. Fanout is bounded to two indexed repositories and explicitly reports incomplete coverage; narrow the repository for specific questions.

Derived observations are excluded from product recall by default. The optional provenance-only observation path is gated by `HINDSIGHT_INCLUDE_OBSERVATIONS=true`; it expands source facts and never quotes a generated observation as original evidence. Source facts still use Hindsight's semantic, keyword, entity graph and temporal retrieval paths.
