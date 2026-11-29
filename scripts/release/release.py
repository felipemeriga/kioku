#!/usr/bin/env python3
"""Release planning and narrow Hive edits. No third-party dependencies."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path

PACKAGES = ("backend", "mcp", "frontend", "mihari", "cli", "tsukai", "hindsight")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
LEVELS = {"patch": 0, "minor": 1, "major": 2}


def git(*args, cwd=None):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def dump(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, indent=2) + "\n")


def affected(paths):
    result = set()
    for path in paths:
        if (
            path.startswith((".github/workflows/release", "scripts/release/"))
            or path == ".release/versions.json"
        ):
            result.update(PACKAGES)
        if path.startswith("backend/"):
            result.update(("backend", "mcp"))
        if path.startswith("tsukai/"):
            result.add("tsukai")
        if path.startswith("hindsight/"):
            result.add("hindsight")
        if path.startswith("frontend/"):
            result.add("frontend")
        if path.startswith(("cli/",)) or path == ".github/workflows/cli-native.yml":
            result.update(("cli", "mihari"))
        if path.startswith(("mihari/", "watcher/")):
            result.add("mihari")
        if path in (".dockerignore", "docker-compose.yml"):
            result.update(("backend", "mcp", "frontend", "mihari"))
    return sorted(result)


def build_matrix(plan):
    # Public Docker namespaces may also be stored as login secrets. GitHub
    # suppresses any job output containing a secret value, even a public name.
    return [
        {
            **{key: value for key, value in item.items() if key != "image"},
            "repository": item["image"].rsplit("/", 1)[1],
        }
        for item in plan["images"]
    ]


def bump(version, level="patch"):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"Expected stable major.minor.patch, got {version!r}")
    if level not in LEVELS:
        raise ValueError(f"Unknown release level: {level}")
    major, minor, patch = map(int, version.split("."))
    if level == "major":
        return f"{major + 1}.0.0"
    if level == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def release_levels(base, head, packages):
    """Read labels on merged PRs; direct pushes and unlabeled PRs are patches."""
    result = dict.fromkeys(packages, "patch")
    if not base:
        return result
    repository = os.environ.get("GITHUB_REPOSITORY")
    for line in git(
        "log", "--first-parent", "--reverse", "--format=%H%x09%s", f"{base}..{head}"
    ).splitlines():
        sha, subject = line.split("\t", 1)
        changed = affected(git("diff", "--name-only", f"{sha}^1", sha).splitlines())
        match = re.fullmatch(r"Merge pull request #(\d+) from .+", subject)
        if not match or not changed:
            continue
        if not repository:
            raise ValueError("GITHUB_REPOSITORY is required to read PR release labels")
        pr = json.loads(
            subprocess.check_output(
                ["gh", "api", f"repos/{repository}/pulls/{match[1]}"], text=True
            )
        )
        if pr.get("merge_commit_sha") != sha or pr.get("base", {}).get("ref") != "main":
            raise ValueError(f"PR #{match[1]} does not match merged main commit {sha}")
        labels = {label["name"] for label in pr.get("labels", [])}
        level = max(
            (name for name in LEVELS if f"release:{name}" in labels),
            key=lambda name: LEVELS[name],
            default="patch",
        )
        for package in changed:
            if package in result and LEVELS[level] > LEVELS[result[package]]:
                result[package] = level
    return result


def bump_packages(root, packages, levels=None):
    levels = levels or {}
    versions = json.loads((root / ".release/versions.json").read_text())
    result = {}
    for package in packages:
        level = levels.get(package, "patch")
        if package in ("cli", "frontend"):
            path = root / package / "package.json"
            data = json.loads(path.read_text())
            version = bump(data["version"], level)
            data["version"] = version
            dump(path, data)
            lock_path = root / package / "package-lock.json"
            lock = json.loads(lock_path.read_text())
            lock["version"] = version
            lock["packages"][""]["version"] = version
            dump(lock_path, lock)
            if package == "cli":
                shared = root / "cli/src/lib/version.ts"
                entry = shared if shared.exists() else root / "cli/src/index.ts"
                updated, count = re.subn(
                    r'const VERSION = "[^"]+";',
                    f'const VERSION = "{version}";',
                    entry.read_text(),
                )
                if count != 1:
                    raise ValueError("CLI VERSION constant not found exactly once")
                entry.write_text(updated)
        elif package in ("backend", "tsukai"):
            path = root / package / "pyproject.toml"
            text = path.read_text()
            match = re.search(r'^version = "([^"]+)"', text, re.MULTILINE)
            version = bump(match[1], level)
            path.write_text(text[: match.start(1)] + version + text[match.end(1) :])
            project_name = "kioku-tsukai" if package == "tsukai" else package
            lock = root / package / "uv.lock"
            updated, count = re.subn(
                rf'(\[\[package\]\]\nname = "{project_name}"\nversion = ")[^"]+("\n)',
                rf"\g<1>{version}\2",
                lock.read_text(),
            )
            if count != 1:
                raise ValueError(
                    f"{package} uv.lock project stanza not found exactly once"
                )
            lock.write_text(updated)
            if package == "tsukai":
                versions[package] = version
        else:
            version = versions[package] = bump(versions[package], level)
        result[package] = version
    dump(root / ".release/versions.json", versions)
    return result


def prepare(root, source):
    ledger_prefix = "release/deployed-"
    git("fetch", "origin", "main", "--tags", cwd=root)
    head = git("rev-parse", "HEAD", cwd=root)
    remote = git("rev-parse", "origin/main", cwd=root)
    if head != remote:
        raise ValueError("Checkout must be current origin/main")
    pending_path = root / ".release/pending.json"
    pending = json.loads(pending_path.read_text()) if pending_path.exists() else {}
    if git("tag", "--points-at", head, ledger_prefix + "*", cwd=root):
        return None
    if head != source:
        # A later source commit inherits pending.json too. Resume only the
        # exact bot version commit directly above this triggering source.
        if (
            pending.get("source_sha") != source
            or pending.get("release_branch", "main") != "main"
        ):
            return None
        if git("rev-parse", "HEAD^", cwd=root) != source:
            return None
        if (
            git("log", "-1", "--format=%s", cwd=root)
            != "chore(release): bump affected package versions"
        ):
            return None
        return pending
    # Only successful Hive promotions establish a baseline. Failed releases do
    # not hide changes from the next main merge.
    tags = git(
        "tag",
        "--merged",
        head,
        "--sort=-creatordate",
        "--list",
        "release/deployed-*",
        cwd=root,
    ).splitlines()
    base = tags[0] if tags else None
    paths = (
        git("diff", "--name-only", base, head, cwd=root).splitlines() if base else []
    )
    packages = affected(paths) if base else list(PACKAGES)
    if not packages:
        return None
    levels = release_levels(base, head, packages)
    versions = bump_packages(root, packages, levels)
    cloud_dir = "mihari" if (root / "mihari/Dockerfile").exists() else "watcher"
    images = []
    for package in packages:
        if package == "cli":
            continue
        name = cloud_dir if package == "mihari" else package
        context = (
            "."
            if package in ("mihari", "hindsight")
            else ("backend" if package in ("backend", "mcp") else package)
        )
        images.append(
            {
                "package": package,
                "version": versions[package],
                "image": f"felipemeriga1/kioku-{name}",
                "context": context,
                "dockerfile": "hindsight/Dockerfile"
                if package == "hindsight"
                else f"{cloud_dir}/Dockerfile"
                if package == "mihari"
                else f"{context}/Dockerfile" + (".mcp" if package == "mcp" else ""),
                "tag": f"{versions[package]}-{source[:12]}",
            }
        )
    plan = {
        "source_sha": source,
        "release_branch": "main",
        "versions": versions,
        "release_levels": levels,
        "major": "major" in levels.values(),
        "images": images,
        "cli": "cli" in packages,
        "cloud_directory": cloud_dir,
    }
    dump(pending_path, plan)
    return plan


def update_hive(root, plan, results):
    expected = {item["package"]: item for item in plan["images"]}
    received = {item["package"]: item for item in results}
    if set(expected) != set(received) or len(results) != len(received):
        raise ValueError("Build results must match planned images exactly")
    edits = []
    for package, image in expected.items():
        item = received[package]
        if not DIGEST.fullmatch(item["digest"]) or item["image"] != image["image"]:
            raise ValueError("Unexpected image or invalid digest")
        targets = (
            ["backend", "worker"]
            if package == "backend"
            else [plan["cloud_directory"] if package == "mihari" else package]
        )
        for service in targets:
            path = root / "kioku" / service / "docker-compose.yml"
            text = path.read_text()
            # Change only the intended service image, preserving env/KMS,
            # comments, bind mounts and unrelated services byte-for-byte.
            pattern = rf"(?m)^(    image: ){re.escape(image['image'])}(?::[^\s]+|@[^\s]+)?([ \t]*)$"
            replacement = f"{image['image']}:{image['tag']}@{item['digest']}"
            updated, count = re.subn(
                pattern,
                lambda m, replacement=replacement: m[1] + replacement + m[2],
                text,
            )
            if count != 1:
                raise ValueError(
                    f"Expected one matching image in {path}; Hive topology/name needs migration first"
                )
            edits.append((path, updated))
    for path, updated in edits:
        path.write_text(updated)


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--source", required=True)
    p.add_argument("--output", required=True)
    p = sub.add_parser("hive")
    p.add_argument("--root", required=True, type=Path)
    p.add_argument("--plan", required=True, type=Path)
    p.add_argument("--results", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        plan = prepare(Path.cwd(), args.source)
        dump(args.output, plan)
    else:
        results = [json.loads(p.read_text()) for p in args.results.glob("*.json")]
        update_hive(args.root, json.loads(args.plan.read_text()), results)


if __name__ == "__main__":
    main()
