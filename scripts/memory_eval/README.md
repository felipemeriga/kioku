# Manual agent-memory replay

Run from an authorized repository with a current Kioku CLI and an existing MCP binding. Keep the real manifest and receipts outside the repository. The example is synthetic and cannot exercise a real archive as written.

1. Put real questions and explicit folder and offset-aware `as_of` filters in a private copy of [example.json](example.json). Optional filters are `from_date`, `through_date`, `timezone`, and `session`. Use synthetic case labels in the manifest.
2. Freeze the manifest and record its SHA-256 independently (`shasum -a 256 /private/path/queries.json`). Choose an offset-aware cutoff ceiling before the activity you want to exclude. Every question must be at or below that ceiling.
3. Run manually with a fresh output filename.

```bash
python3 /path/to/kioku/scripts/memory_eval/live_replay.py \
  --queries /private/path/queries.json --sha256 "$SEALED_MANIFEST_SHA256" \
  --cutoff-ceiling 2026-01-15T18:00:00Z \
  --output /private/path/replay.jsonl \
  --strategy journal-guided --evidence-mode cached-preview
```

Use `--strategy original --evidence-mode hydrate` for a baseline. Use the same manifest and cutoff for the comparison. Each trial searches at most 10 matches and opens at most two distinct signed references. Journal-guided discovery can return hints without searching originals. A separate, explicitly scoped replay can pin an original session for follow-up.

The runner opens only the input manifest and creates its receipt exclusively with mode `0600`. The JSONL receipt can contain private source excerpts and signed references. Protect it accordingly. The console prints counts, case labels, and search timings. Check for the terminal completion record after interruptions.

Journal hints, original excerpts, deferred locators, and successful signed reads are separate observations. They measure whether the retrieval stages responded and expose no answer accuracy score. The runner loads no answer annotations.

Run the mocks-only tests locally with `python3 -m unittest discover -s scripts/memory_eval -p 'test_*.py'`. They make no live requests.

Each trial also checks original match and signed-read recording times, and journal capture and sync times, against the query's `as_of`. The counts are per timestamp. `cutoff_violations` counts times after the cutoff. `cutoff_unverifiable` counts missing, invalid, or offset-free times. The runner retains the receipt in both cases. These checks use metadata and do not establish that a journal report is original evidence.


## Deterministic source-quality evaluation

`quality_metrics.py` scores a sealed real-source regression after retrieval;
`service_replay.py` collects a bounded read-only replay from the deployed service;
`compare_quality.py` compares reports with identical cases, gold, source snapshot,
scorer and budgets. None calls a judge model, changes retrieval, writes production
data, creates chat conversations or registers evaluation in CI.

The service replay uses existing authorized SSH access. Its credentials stay in
the backend environment. This boundary is **deployed service functions**, not the
public MCP authentication flow, normal agent planning, generated chat answers or
browser latency. The existing `live_replay.py` above remains the public CLI/MCP
transport smoke; its receipt schema is deliberately different.

### Metrics and denominators

| Metric | Deterministic definition |
| --- | --- |
| Session discovery recall | Fraction of labelled evidence units whose original session appears in time-valid journal hints; alternatives count once |
| Original pointer Recall@1/5/10 | Fraction of labelled units with an expected session/event locator in the deduplicated top k |
| Visible evidence Recall@1/5/10 | Same locator **and** its reviewed exact quote visible in the returned excerpt or a read of that same record |
| Complete tool-context coverage | Labelled source quotes anywhere in returned originals and read neighbours; separate from ranked locator recall |
| MRR | Mean reciprocal rank of the first labelled source within the fixed returned budget |
| Complete evidence cases | Positive questions for which all labelled units are visible |
| Evidence facets | Visible/expected counts for correction, outcome, scope and status anchors; not correctness of a generated conclusion |
| Weekly inventory recall | Returned session/day groups versus **all** groups in the frozen journal inventory for the explicit period |
| Journal entry visibility | Complete timestamped entry bodies present in the returned previews, versus every frozen entry in the period; equivalent ISO timestamp formats are normalized |
| Source conformance | Returned folder, role, session, timestamp and exact excerpt compared with the frozen original; future and unverifiable dates reported separately |
| Execution errors | Failed cases divided by every requested case; failed cases keep their evidence units in recall denominators |
| Stage timings | Observed p50/p95 for discovery, selected-session search, evidence reads and weekly inventory; no model generation or SSH transport time |

Evidence units can have several reviewed alternative originals. An alternative
counts once, not as several independent facts. Source quotations are verified
against the read-only frozen SQLite projection **before** scoring. Journal hints
never count as original evidence. A neighbouring read cannot make a missing top-k
locator count as retrieved. Duplicate chunks of the same event consume one slot.
Missing original coverage and unsupported controls have undefined original recall,
not artificial zeroes or automatically correct abstentions.

Recall is reported both micro (all expected units) and macro (equal positive
question weight), overall and by category. Unlabelled retrieved originals are
**unjudged**, not declared irrelevant. Therefore full precision, abstention
accuracy and generated-answer accuracy remain `null`. Exact-source recall can miss
other valid unlabelled supporting sources; it is not a percentage of correct chat
answers. Do not call it 95% accuracy or compare it with the curated graph score.

### Frozen input contract

Keep query manifest, gold, corpus and receipts in a private directory (`0700`,
files `0600`), outside git. The retrieval caller reads the query manifest only.
Gold is opened later by the scorer. Every report records manifest, gold, corpus,
receipt and scorer hashes, the deployed implementation hash and the retrieval
policy. Incomplete receipts, missing/duplicated cases, altered filters/policies,
excess ranked results, invalid manifest timestamps and mismatched gold are rejected.
Unverifiable response timestamps remain flagged in the receipt/report, not dropped.

The query manifest has `schema_version`, `corpus_sha256`, `policy` and `queries`.
Each query has `case_id`, `question`, `kind` (`original` or `activity`), `category`
and explicit `filters` (`folder` UUID, offset-aware `as_of`, IANA `timezone`, and
optional `from_date`/`through_date`). Activity periods must be explicit.

Gold has the exact `query_sha256`, matching `corpus_sha256`, an honest
`evaluation_kind`, and a `cases` object keyed by case ID. Each original-backed
case has `answerability: original` and `units`; each unit has `id`, `facet` and
`alternatives`. Each alternative has `session_id`, `event_id`, `recorded_at`,
`role`, `source_sha256` and a nonempty literal `quote`. Journal inventory cases
list `activity_groups` as native session ID plus `|YYYY-MM-DD`. The scorer checks
that inventory labels cover the complete frozen period, not a handpicked subset.

Use `journal_only` or `unsupported` for controls without original-backed labels.
Their execution/source observations remain reported without inventing an answer
accuracy denominator. Existing native reports are evidence of what was reported;
quoting one does not independently prove its claims about deployment or runtime.

### Fixed retrieval policy

The initial baseline returns at most ten unique originals, reads at most two
signed references (4,000 characters, one record before/after), and uses no agent
query reformulation. Journal-guided mode follows at most three distinct discovered
sessions, then interleaves their ranked candidates before applying the same ten-
record output budget. Original mode searches the folder directly. The different
plans can issue different numbers of calls; timings include those calls and
**are not an equal-call-count storage benchmark**. Weekly inventory paginates up
to ten 50-group pages; truncation is retained as an explicit limitation.

Latency itself is an observation, not deterministic or statistically significant
from one pass. Scoring the same frozen receipt with the same scorer is
deterministic. Keep fresh output paths; never overwrite a failed run or retune the
questions/labels to make a candidate pass. Reserve genuinely unseen questions for
a later evaluation; a sealed hash does not make already reviewed questions blind.

```bash
python3 scripts/memory_eval/service_replay.py \
  --queries /private/queries.json --sha256 SEALED_QUERY_SHA256 \
  --user-id AUTHORIZED_USER_UUID --host AUTHORIZED_SSH_HOST \
  --strategy journal_guided --output /private/replay.jsonl
python3 scripts/memory_eval/quality_metrics.py \
  --queries /private/queries.json --gold /private/gold.json \
  --corpus /private/corpus-v3.sqlite --receipt /private/replay.jsonl \
  --output /private/report.json
python3 scripts/memory_eval/compare_quality.py \
  --baseline /private/baseline-report.json --candidate /private/report.json \
  --output /private/comparison.json
python3 -m unittest discover -s scripts/memory_eval -p 'test_*.py'
```

### Historical pre-Hindsight baseline — 2026-11-28

These measurements predate the production Hindsight rollout and its subsequent
query/provenance fixes. They are retained as a reproducible historical regression,
not a claim about current production quality. Use a fresh receipt to evaluate the
current implementation; generated-answer accuracy is measured separately by the
manual lifecycle evaluation under `hindsight/eval/`.

The private dataset contains **42 cases based on real c360-lead work**: 11 topic
history, eight controlled paraphrases, ten scope/status, four exact historical
cutoffs, four weekly inventories, three archive-gap controls and two unsupported
controls. These are previously reviewed regression questions, not 42 verbatim
user questions or an independent holdout. The 33 original-backed questions contain
85 evidence-unit checks against 43 distinct original records. The four inventory
periods cover 66 session/day groups. Manifest SHA-256:
`39f133eeb9d8bc6ef73f9454c8daaeb19237d8b0d1ae3e65cc3630607e118424`.

| Observation | Original strategy | Journal-guided strategy |
| --- | --- | --- |
| Executed cases | 42 | 42 |
| Cases with an error | 34/42 | 5/42 |
| Weekly inventory groups found | 66/66 | 66/66 |
| Expected-unit session discovery | Not applicable | 73/85 (85.88%) |
| Exact labelled originals/quotes found at 10 | 0/85 | 2/85 (2.35%) |
| Labelled quotes anywhere in complete tool context | 0/85 | 3/85 (3.53%) |
| Complete journal entry bodies visible without opening references | 353/835 | 353/835 |
| Truncated journal group previews | 26/66 | 26/66 |
| MRR on 33 positive questions | 0 | 0.01389 |
| Total service-plan p50 / p95 | 5.320 / 5.896 s | 7.069 / 10.808 s |
| Original/evidence rows checked | 50 | 541 |
| Hint timestamps checked | 0 | 220 |
| Source/time conformance issues observed | 0 | 0 |

All expected originals were separately checked through a scoped read-only DB
query: **43/43 present, displayable, non-inherited and indexed**. This distinguishes
an available-source selection problem from absent gold data. It does not prove
that every other original in the archive is indexed.

Journal-guided discovery had zero failed calls out of 38 (p95 1.324 s). Selected-
session original searches had five timeouts out of 43 calls (p95 5.294 s). The 64
signed reads succeeded (p95 3.414 s). The broad original strategy hit its timeout
in 34/38 discovery calls. No retry or timeout increase was used to hide failures.
The guided strategy completed 29 cases that failed in the broad-search plan, but
its extra successful calls also make its observed total latency longer.

The strict source metric is poor under this fixed, no-refinement plan. A separate
diagnostic found only three of the 85 exact quote anchors anywhere in all returned
excerpts, so duplicate source IDs alone do not explain the low score. These are
selected-source regressions, **not 2.35% overall Kioku answer accuracy**: journals,
other valid unlabelled records and an agent's adaptive follow-up queries can still
support answers. Weekly inventory success likewise does not certify the wording
or completeness of generated weekly reports. Only 353 of the 835 frozen entry
bodies in these periods were fully visible in initial previews. This plan does
not open journal references: 26 groups were truncated, and expanding those
references is needed before interpreting preview coverage as missing work.
Timestamp values, rather than raw ISO formatting, are compared: `.852` and
`.852000` must not cause a false missing-entry result.

The actionable priorities are therefore: broad-query timeout/scoring cost;
original selection within a correctly discovered session; and better retrieval
for paraphrases. Source preservation and weekly group enumeration passed this
bounded check. Do not make a new graph/vector architectural change based only on
these observations; change one retrieval behavior, replay the same manifest,
compare errors/recall/facets and inspect latency with the same policy.

Private run directory:
`/Users/feliperamosdasilva/personal_projects/kioku-experiments/memory-quality-2026-11-28`.
It contains sealed queries/gold, both raw receipts, `original-report-v4.json`,
`journal-guided-report-v4.json`, `comparison-v2.json`, and the read-only
`index-coverage.sql`/`index-coverage.json`. It references the verified source corpus
from the isolated graph POC; it does not depend on Neo4j running. Private content
and signed references are not included in this repository.

Both final receipts were rescored twice with the final scorer; corresponding JSON
reports were byte-identical. The local suite has 19 tests covering known numeric
results, source identity/time checks, unsupported filters, sealed inputs, missing
cases, repeated chunks, partial previews and read-versus-ranking distinctions.
Earlier reports remain private as intermediate diagnostics; compare reports made
with the same final scorer hash.
