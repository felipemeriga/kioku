import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from release import (
    affected,
    build_matrix,
    bump,
    bump_packages,
    prepare,
    release_levels,
    update_hive,
)


class ReleaseTests(unittest.TestCase):
    def test_matrix_omits_public_namespace_that_can_match_a_login_secret(self):
        plan = {
            "images": [
                {
                    "package": "backend",
                    "image": "felipemeriga1/kioku-backend",
                    "tag": "0.1.1",
                    "dockerfile": "backend/Dockerfile",
                }
            ]
        }
        matrix = build_matrix(plan)
        self.assertNotIn("felipemeriga1", json.dumps(matrix))
        self.assertEqual(matrix[0]["repository"], "kioku-backend")
        self.assertEqual(matrix[0]["dockerfile"], "backend/Dockerfile")

    def test_dependency_impact(self):
        self.assertEqual(affected(["backend/services/search.py"]), ["backend", "mcp"])
        self.assertEqual(affected(["cli/package-lock.json"]), ["cli", "mihari"])
        self.assertEqual(affected(["frontend/src/App.tsx"]), ["frontend"])
        self.assertEqual(affected(["mihari/mihari.py"]), ["mihari"])
        self.assertEqual(affected(["README.md", "docs/design.md"]), [])
        self.assertEqual(len(affected(["scripts/release/release.py"])), 7)
        self.assertEqual(affected(["tsukai/src/tsukai/native.py"]), ["tsukai"])

    def test_versions_patch_and_lockfiles_stay_consistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".release").mkdir()
            (root / ".release/versions.json").write_text(
                '{"mcp":"0.1.0","mihari":"0.1.0"}'
            )
            for package in ("frontend", "cli"):
                (root / package / "src").mkdir(parents=True)
                (root / package / "package.json").write_text('{"version":"1.2.3"}')
                (root / package / "package-lock.json").write_text(
                    '{"version":"1.2.3","packages":{"":{"version":"1.2.3"}}}'
                )
            (root / "cli/src/index.ts").write_text('const VERSION = "1.2.3";\n')
            (root / "backend").mkdir()
            (root / "backend/pyproject.toml").write_text(
                '[project]\nname = "backend"\nversion = "0.1.0"\n'
            )
            (root / "backend/uv.lock").write_text(
                '[[package]]\nname = "backend"\nversion = "0.1.0"\n\n[[package]]\nname = "other"\nversion = "4.0.0"\n'
            )
            result = bump_packages(
                root, ["frontend", "cli", "backend", "mcp", "mihari"]
            )
            self.assertEqual(result["cli"], "1.2.4")
            self.assertEqual(
                json.loads((root / "cli/package-lock.json").read_text())["packages"][
                    ""
                ]["version"],
                "1.2.4",
            )
            self.assertIn(
                'const VERSION = "1.2.4"', (root / "cli/src/index.ts").read_text()
            )
            self.assertIn(
                'name = "backend"\nversion = "0.1.1"',
                (root / "backend/uv.lock").read_text(),
            )
            self.assertIn(
                'name = "other"\nversion = "4.0.0"',
                (root / "backend/uv.lock").read_text(),
            )

    def test_tsukai_version_and_lock_are_bumped_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".release").mkdir()
            (root / ".release/versions.json").write_text('{"tsukai":"0.1.0"}')
            (root / "tsukai").mkdir()
            (root / "tsukai/pyproject.toml").write_text(
                '[project]\nname = "kioku-tsukai"\nversion = "0.1.0"\n'
            )
            (root / "tsukai/uv.lock").write_text(
                '[[package]]\nname = "kioku-tsukai"\nversion = "0.1.0"\n'
            )
            self.assertEqual(bump_packages(root, ["tsukai"]), {"tsukai": "0.1.1"})
            for file in ("pyproject.toml", "uv.lock"):
                self.assertIn('version = "0.1.1"', (root / "tsukai" / file).read_text())
            self.assertEqual(
                json.loads((root / ".release/versions.json").read_text())["tsukai"],
                "0.1.1",
            )

    def test_tsukai_hive_promotion_only_patches_runner_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "kioku/tsukai/docker-compose.yml"
            path.parent.mkdir(parents=True)
            original = "    image: felipemeriga1/kioku-tsukai:bootstrap\n    environment:\n      - CLAUDE_CODE_OAUTH_TOKEN=${CLAUDE_CODE_OAUTH_TOKEN}\n"
            path.write_text(original)
            image = {
                "package": "tsukai",
                "image": "felipemeriga1/kioku-tsukai",
                "tag": "0.1.1-abcdef",
            }
            result = {**image, "digest": "sha256:" + "a" * 64}
            update_hive(root, {"images": [image]}, [result])
            self.assertEqual(
                path.read_text(),
                original.replace(":bootstrap", ":0.1.1-abcdef@sha256:" + "a" * 64),
            )

    def test_tsukai_plan_builds_only_its_own_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                patch(
                    "release.git",
                    side_effect=[
                        "",
                        "head",
                        "head",
                        "",
                        "release/deployed-base",
                        "tsukai/src/tsukai/app.py",
                    ],
                ),
                patch("release.release_levels", return_value={"tsukai": "patch"}),
                patch("release.bump_packages", return_value={"tsukai": "0.1.1"}),
            ):
                plan = prepare(root, "head")
            self.assertFalse(plan["cli"])
            self.assertEqual(len(plan["images"]), 1)
            self.assertEqual(plan["images"][0]["package"], "tsukai")
            self.assertEqual(plan["images"][0]["context"], "tsukai")
            self.assertEqual(plan["images"][0]["dockerfile"], "tsukai/Dockerfile")

    def test_hindsight_uses_root_build_context_and_private_hive_service(self):
        self.assertEqual(
            affected(["hindsight/kioku_hindsight/provider.py"]), ["hindsight"]
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                patch(
                    "release.git",
                    side_effect=[
                        "",
                        "head",
                        "head",
                        "",
                        "release/deployed-base",
                        "hindsight/Dockerfile",
                    ],
                ),
                patch("release.release_levels", return_value={"hindsight": "patch"}),
                patch("release.bump_packages", return_value={"hindsight": "0.1.1"}),
            ):
                plan = prepare(root, "head")
            image = plan["images"][0]
            self.assertEqual(image["context"], ".")
            self.assertEqual(image["dockerfile"], "hindsight/Dockerfile")
            path = root / "kioku/hindsight/docker-compose.yml"
            path.parent.mkdir(parents=True)
            path.write_text("    image: felipemeriga1/kioku-hindsight:bootstrap\n")
            update_hive(
                root,
                plan,
                [
                    {
                        "package": "hindsight",
                        "image": image["image"],
                        "digest": "sha256:" + "a" * 64,
                    }
                ],
            )
            self.assertIn("0.1.1-head@sha256:", path.read_text())

    def test_invalid_version_rejected(self):
        with self.assertRaises(ValueError):
            bump("1.0.0-beta")

    def test_release_levels_and_semver_bumps(self):
        self.assertEqual(bump("1.2.3"), "1.2.4")
        self.assertEqual(bump("1.2.3", "minor"), "1.3.0")
        self.assertEqual(bump("1.2.3", "major"), "2.0.0")
        with self.assertRaises(ValueError):
            bump("1.2.3", "unknown")

    def test_merged_pr_labels_apply_only_to_affected_packages(self):
        commits = "a\tMerge pull request #42 from user/feature\nb\tDirect fix"
        pr = {
            "merge_commit_sha": "a",
            "base": {"ref": "main"},
            "labels": [{"name": "release:minor"}],
        }
        with (
            patch.dict("release.os.environ", {"GITHUB_REPOSITORY": "owner/kioku"}),
            patch(
                "release.git",
                side_effect=[commits, "frontend/src/App.tsx", "backend/api.py"],
            ),
            patch(
                "release.subprocess.check_output", return_value=json.dumps(pr)
            ) as api,
        ):
            levels = release_levels("deployed", "head", ["frontend", "backend", "mcp"])
        self.assertEqual(
            levels, {"frontend": "minor", "backend": "patch", "mcp": "patch"}
        )
        api.assert_called_once_with(
            ["gh", "api", "repos/owner/kioku/pulls/42"], text=True
        )

    def test_major_wins_over_minor_for_same_package(self):
        commits = (
            "a\tMerge pull request #42 from user/feature\n"
            "b\tMerge pull request #43 from user/breaking"
        )
        prs = [
            {
                "merge_commit_sha": sha,
                "base": {"ref": "main"},
                "labels": [{"name": label}],
            }
            for sha, label in (("a", "release:minor"), ("b", "release:major"))
        ]
        with (
            patch.dict("release.os.environ", {"GITHUB_REPOSITORY": "owner/kioku"}),
            patch(
                "release.git", side_effect=[commits, "cli/src/index.ts", "cli/src/x.ts"]
            ),
            patch(
                "release.subprocess.check_output",
                side_effect=[json.dumps(pr) for pr in prs],
            ),
        ):
            self.assertEqual(
                release_levels("deployed", "head", ["cli", "mihari"]),
                {"cli": "major", "mihari": "major"},
            )

    def test_hive_updates_backend_and_worker_preserving_secrets_mounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = "services:\n  backend:\n    image: felipemeriga1/kioku-backend:latest\n    environment:\n      - AWS_SECRET_ACCESS_KEY=${AWS_SECRET_ACCESS_KEY}\n    volumes:\n      - /data:/data\n"
            for service in ("backend", "worker"):
                path = root / "kioku" / service / "docker-compose.yml"
                path.parent.mkdir(parents=True)
                path.write_text(original)
            image = {
                "package": "backend",
                "image": "felipemeriga1/kioku-backend",
                "tag": "0.1.1-abcdef",
            }
            result = {**image, "digest": "sha256:" + "a" * 64}
            update_hive(root, {"images": [image]}, [result])
            for service in ("backend", "worker"):
                text = (root / "kioku" / service / "docker-compose.yml").read_text()
                self.assertEqual(
                    text,
                    original.replace(":latest", ":0.1.1-abcdef@sha256:" + "a" * 64),
                )
            # Repeated application is byte-identical.
            update_hive(root, {"images": [image]}, [result])

    def test_hive_validation_is_atomic_and_rejects_missing_or_extra_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = root / "kioku/backend/docker-compose.yml"
            p.parent.mkdir(parents=True)
            p.write_text("    image: felipemeriga1/kioku-backend:latest\n")
            image = {
                "package": "backend",
                "image": "felipemeriga1/kioku-backend",
                "tag": "0.1.1",
            }
            result = {**image, "digest": "sha256:" + "b" * 64}
            with self.assertRaises(FileNotFoundError):
                update_hive(root, {"images": [image]}, [result])
            self.assertIn(":latest", p.read_text())
            for results in ([], [result, result], [{**result, "digest": "bad"}]):
                with self.assertRaises(ValueError):
                    update_hive(root, {"images": [image]}, results)

    def test_stale_trigger_skips_without_bump(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("release.git", side_effect=["", "new", "new", ""]),
        ):
            self.assertIsNone(prepare(Path(tmp), "old"))

    def test_retry_uses_same_version_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".release").mkdir()
            plan = {"source_sha": "old", "versions": {"cli": "1.0.1"}}
            (root / ".release/pending.json").write_text(json.dumps(plan))
            with patch(
                "release.git",
                side_effect=[
                    "",
                    "releasecommit",
                    "releasecommit",
                    "",
                    "old",
                    "chore(release): bump affected package versions",
                ],
            ):
                self.assertEqual(prepare(root, "old"), plan)

    def test_newer_commit_inheriting_pending_plan_cannot_resume_old_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".release").mkdir()
            (root / ".release/pending.json").write_text(
                json.dumps({"source_sha": "old"})
            )
            with patch(
                "release.git", side_effect=["", "newer", "newer", "", "releasecommit"]
            ):
                self.assertIsNone(prepare(root, "old"))

    def test_completed_release_skips(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch(
                "release.git", side_effect=["", "head", "head", "release/deployed-head"]
            ),
        ):
            self.assertIsNone(prepare(Path(tmp), "head"))


if __name__ == "__main__":
    unittest.main()
