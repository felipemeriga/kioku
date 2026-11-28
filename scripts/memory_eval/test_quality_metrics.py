import copy
import hashlib
import io
import json
import sqlite3
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

from compare_quality import compare
from quality_metrics import aggregate, run, score_case, validate


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE records(id,session_id,event_at,role,source_sha256,text);
        INSERT INTO records VALUES('a','s','2026-01-01T10:00:00Z','assistant','sha','Plan first. Later measured 12 ms.');
        INSERT INTO records VALUES('b','s','2026-01-01T10:01:00Z','assistant','sha2','Deployment remains pending.');
        CREATE TABLE metadata(key,value);
        INSERT INTO metadata VALUES('snapshot_sha256','"snapshot"');
        """)
        self.query = {
            "case_id": "q",
            "category": "scope",
            "kind": "original",
            "filters": {"folder": "f", "as_of": "2026-01-01T10:01:00Z"},
        }
        self.candidate = {
            "event_id": "a",
            "session_id": "s",
            "folder_id": "f",
            "role": "assistant",
            "recorded_at": "2026-01-01T10:00:00Z",
            "excerpt": "Plan first.",
        }
        self.alt = {**self.candidate, "source_sha256": "sha", "quote": "measured 12 ms"}
        self.case = {
            "category": "scope",
            "answerability": "original",
            "units": [{"id": "u", "facet": "status", "alternatives": [self.alt]}],
        }
        self.trial = {"status": "ok", "latency_ms": 12, "records": [self.candidate]}

    def score(self, trial=None, case=None):
        return score_case(
            self.query, case or self.case, trial or self.trial, self.db, [1, 5]
        )

    def test_locator_is_not_visible_evidence(self):
        row = self.score()
        self.assertEqual(row["metrics_at_k"]["1"]["pointer_recall"], 1)
        self.assertEqual(row["metrics_at_k"]["1"]["visible_recall"], 0)
        self.assertEqual(row["metrics_at_k"]["1"]["missing_visible_units"], ["u"])

    def test_same_record_read_can_supply_quote_but_neighbour_cannot_supply_rank(self):
        read = {**self.candidate, "excerpt": "Later measured 12 ms."}
        trial = {**self.trial, "evidence": [read]}
        self.assertEqual(self.score(trial)["metrics_at_k"]["1"]["visible_recall"], 1)
        self.assertEqual(
            self.score({**trial, "records": []})["metrics_at_k"]["1"]["visible_recall"],
            0,
        )
        self.assertEqual(
            self.score({**trial, "records": []})["context_visible_hits"], 1
        )

    def test_source_role_session_text_and_time_are_checked(self):
        for change, issue in [
            ({"role": "user"}, "source_identity_mismatch"),
            ({"session_id": "other"}, "source_identity_mismatch"),
            ({"excerpt": "invented"}, "excerpt_not_exact_original"),
            ({"recorded_at": "2026-01-01T10:02:00Z"}, "future_record"),
            ({"recorded_at": None}, "unverifiable_time"),
        ]:
            with self.subTest(issue=issue):
                row = self.score(
                    {**self.trial, "records": [{**self.candidate, **change}]}
                )
                self.assertIn(issue, row["source_issues"])
                self.assertEqual(row["metrics_at_k"]["5"]["pointer_recall"], 0)

    def test_exact_boundary_inclusive_and_deduplicated_ranking(self):
        irrelevant = {
            "event_id": "b",
            "session_id": "s",
            "folder_id": "f",
            "role": "assistant",
            "recorded_at": "2026-01-01T10:01:00Z",
            "excerpt": "Deployment remains pending.",
        }
        row = self.score(
            {**self.trial, "records": [irrelevant, irrelevant, self.candidate]}
        )
        self.assertEqual(row["reciprocal_rank"], 0.5)
        self.assertEqual(row["returned_unique_originals"], 2)
        self.assertEqual(row["source_issues"], {})
        self.assertEqual(row["unjudged_originals"], 1)

    def test_alternative_source_is_one_unit_not_two(self):
        case = copy.deepcopy(self.case)
        case["units"][0]["alternatives"].append(
            {**self.alt, "event_id": "b", "quote": "pending"}
        )
        row = self.score(case=case)
        self.assertEqual(row["metrics_at_k"]["5"]["units"], 1)
        self.assertEqual(row["metrics_at_k"]["5"]["pointer_hits"], 1)

    def test_failed_case_stays_in_recall_and_error_denominators(self):
        good = self.score()
        bad = self.score({"status": "error", "latency_ms": 50, "records": []})
        result = aggregate([good, bad], [1, 5])
        self.assertEqual(result["cases"], 2)
        self.assertEqual(result["error_rate"], 0.5)
        self.assertEqual(result["mrr"], 0.5)
        self.assertEqual(result["at_k"]["5"]["pointer_recall_micro"], 0.5)
        self.assertEqual(result["latency_p95_ms"], 50)

    def test_missing_originals_are_not_zero_recall_or_correct_abstention(self):
        row = self.score(
            case={"category": "scope", "answerability": "journal_only", "units": []}
        )
        self.assertIsNone(row["reciprocal_rank"])
        self.assertIsNone(aggregate([row], [1, 5])["mrr"])

    def test_gold_is_verified_against_source_not_keyword_guess(self):
        queries = {
            "corpus_sha256": "snapshot",
            "policy": {"ks": [1], "rank_budget": 1},
            "queries": [self.query],
        }
        gold = {
            "query_sha256": "digest",
            "corpus_sha256": "snapshot",
            "cases": {"q": self.case},
        }
        validate(queries, gold, self.db, "digest")
        for mutation in [
            {"quote": "not in original"},
            {"role": "user"},
            {"source_sha256": "changed"},
            {"recorded_at": "2026-01-01T10:02:00Z"},
        ]:
            bad = copy.deepcopy(gold)
            bad["cases"]["q"]["units"][0]["alternatives"][0].update(mutation)
            with self.assertRaisesRegex(ValueError, "Gold evidence"):
                validate(queries, bad, self.db, "digest")

    def test_receipt_sealing_completeness_and_private_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            source = sqlite3.connect(p / "source.sqlite")
            self.db.backup(source)
            source.close()
            queries = {
                "corpus_sha256": "snapshot",
                "policy": {"ks": [1, 5], "rank_budget": 5},
                "queries": [self.query],
            }
            (p / "queries").write_text(json.dumps(queries))
            query_hash = hashlib.sha256((p / "queries").read_bytes()).hexdigest()
            gold = {
                "query_sha256": query_hash,
                "corpus_sha256": "snapshot",
                "evaluation_kind": "regression",
                "cases": {"q": self.case},
            }
            (p / "gold").write_text(json.dumps(gold))
            header = {
                "record_type": "run",
                "query_sha256": query_hash,
                "corpus_sha256": "snapshot",
                "policy": queries["policy"],
            }
            trial = {
                **self.trial,
                "record_type": "trial",
                "case_id": "q",
                "filters": self.query["filters"],
            }
            complete = {"record_type": "completion", "cases": 1}
            args = SimpleNamespace(
                queries=p / "queries",
                gold=p / "gold",
                corpus=p / "source.sqlite",
                receipt=p / "receipt",
                output=p / "report",
            )
            variants = [
                [header, trial],
                [header, trial, trial, complete],
                [header, {**trial, "filters": {}}, complete],
                [{**header, "policy": {}}, trial, complete],
            ]
            for rows in variants:
                (p / "receipt").write_text("\n".join(map(json.dumps, rows)))
                with self.assertRaises(ValueError):
                    run(args)
                self.assertFalse(args.output.exists())
            (p / "receipt").write_text(
                "\n".join(map(json.dumps, [header, trial, complete]))
            )
            with redirect_stdout(io.StringIO()):
                run(args)
            report = json.loads(args.output.read_text())
            self.assertIsNone(report["precision"])
            self.assertIsNone(report["generated_answer_accuracy"])
            self.assertEqual(stat.S_IMODE(args.output.stat().st_mode), 0o600)
            self.assertEqual(
                compare(report, copy.deepcopy(report))["changes"]["overall"][
                    "error_count_delta"
                ],
                0,
            )
            changed = copy.deepcopy(report)
            changed["policy"]["rank_budget"] = 6
            with self.assertRaisesRegex(ValueError, "policy"):
                compare(report, changed)
            with self.assertRaises(FileExistsError), redirect_stdout(io.StringIO()):
                run(args)

    def test_hint_time_and_missing_source_are_not_silently_certified(self):
        trial = {
            **self.trial,
            "records": [{**self.candidate, "event_id": "unknown"}],
            "discovery": {
                "journal_hints": [
                    {"session_id": "s", "captured_at": "2026-01-01T10:02:00Z"}
                ]
            },
        }
        row = score_case(self.query, self.case, trial, self.db, [1], "journal_guided")
        self.assertEqual(row["source_issues"]["outside_frozen_inventory"], 1)
        self.assertEqual(row["source_issues"]["future_journal_hint"], 1)
        self.assertEqual(row["source_issues"]["unverifiable_journal_hint_time"], 1)
        self.assertEqual(row["metrics_at_k"]["1"]["pointer_hits"], 0)

    def test_inventory_coverage_does_not_certify_visible_journal_content(self):
        self.db.executescript("""
        CREATE TABLE journals(session_id,captured_at,body);
        INSERT INTO journals VALUES('native','2026-01-01T10:00:00Z','first activity');
        INSERT INTO journals VALUES('native','2026-01-01T10:00:30Z','second activity');
        """)
        query = {
            **self.query,
            "kind": "activity",
            "filters": {
                **self.query["filters"],
                "from_date": "2026-01-01",
                "through_date": "2026-01-01",
            },
        }
        case = {
            "category": "scope",
            "answerability": "journal_inventory",
            "units": [],
            "activity_groups": ["native|2026-01-01"],
        }
        activity = {
            "session_id": "native",
            "date": "2026-01-01",
            "captured_at": "2026-01-01T10:00:30Z",
            "folder_id": "f",
            "summary": "2026-01-01T10:00:00.000+00:00\nfirst activity\n\n2026-01-01T10:00:30Z\nsecond",
            "summary_truncated": True,
        }
        trial = {"status": "ok", "latency_ms": 1, "activity": [activity]}
        row = score_case(query, case, trial, self.db, [1])
        self.assertEqual(row["activity_group_recall"], 1)
        self.assertEqual(row["expected_journal_entries"], 2)
        self.assertEqual(row["fully_visible_journal_entries"], 1)
        row = score_case(
            query,
            case,
            {
                **trial,
                "activity": [{**activity, "captured_at": "2026-01-01T10:02:00Z"}],
            },
            self.db,
            [1],
        )
        self.assertEqual(row["activity_group_recall"], 0)
        self.assertEqual(row["fully_visible_journal_entries"], 0)


if __name__ == "__main__":
    unittest.main()
