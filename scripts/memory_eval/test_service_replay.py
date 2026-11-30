import hashlib
import io
import json
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from service_replay import REMOTE, run


class ServiceReplayTests(unittest.TestCase):
    def test_unsupported_filter_is_rejected_before_network_or_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            manifest = {
                "queries": [
                    {"case_id": "q", "filters": {"session": "must-not-be-ignored"}}
                ]
            }
            path = p / "queries"
            path.write_text(json.dumps(manifest))
            args = SimpleNamespace(
                queries=path,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                output=p / "out",
            )
            with patch("service_replay.subprocess.run") as call:
                with self.assertRaisesRegex(ValueError, "Unsupported"):
                    run(args)
                call.assert_not_called()
            self.assertFalse(args.output.exists())

    def test_distinct_sessions_round_robin_and_read_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "source.py"
            path.write_text("# fixture")
            calls = []
            memory = types.ModuleType("services.agent_memory")
            memory.__file__ = str(path)

            def search(sb, **kwargs):
                calls.append(kwargs)
                if "session" not in kwargs:
                    return {
                        "originals_searched": False,
                        "journal_hints": [
                            {"session_id": "s1"},
                            {"session_id": "s1"},
                            {"session_id": "s2"},
                        ],
                    }
                sid = kwargs["session"]
                return {
                    "matches": [
                        {
                            "session_id": sid,
                            "event_id": sid + str(i),
                            "reference": sid + str(i),
                        }
                        for i in range(2)
                    ]
                }

            memory.search_memory = search
            memory.read_memory = lambda *a, **k: {
                "folder_id": "f",
                "session_id": a[3][:2],
                "evidence": [{"event_id": a[3]}],
            }
            client = types.ModuleType("db.client")
            client.get_supabase = lambda: object()
            services = types.ModuleType("services")
            services.agent_memory = memory
            modules = {
                "db": types.ModuleType("db"),
                "db.client": client,
                "services": services,
                "services.agent_memory": memory,
            }
            policy = {
                "page_size": 10,
                "rank_budget": 10,
                "session_followups": 3,
                "reads": 2,
                "read_chars": 4000,
                "activity_pages": 10,
            }
            query = {
                "case_id": "q",
                "kind": "original",
                "question": "what happened?",
                "filters": {"folder": "f", "as_of": "2026-01-01T00:00:00Z"},
            }
            payload = {
                "user_id": "u",
                "query_sha256": "hash",
                "runner_sha256": "code",
                "strategy": "journal_guided",
                "manifest": {
                    "corpus_sha256": "corpus",
                    "policy": policy,
                    "queries": [query],
                },
            }
            out = io.StringIO()
            with (
                patch.dict("sys.modules", modules),
                patch("sys.stdin", io.StringIO(json.dumps(payload))),
                redirect_stdout(out),
            ):
                exec(compile(REMOTE, "remote-fixture", "exec"), {})  # noqa: S102 - constant owned runner under mocked modules
            rows = [json.loads(line) for line in out.getvalue().splitlines()]
            self.assertEqual(len(calls), 3)
            self.assertEqual(
                [r["event_id"] for r in rows[1]["records"]],
                ["s10", "s20", "s11", "s21"],
            )
            self.assertEqual(len(rows[1]["evidence"]), 2)
            self.assertEqual(rows[1]["evidence"][0]["session_id"], "s1")
            self.assertEqual(rows[1]["evidence"][0]["folder_id"], "f")
            self.assertEqual(rows[-1], {"record_type": "completion", "cases": 1})


if __name__ == "__main__":
    unittest.main()
