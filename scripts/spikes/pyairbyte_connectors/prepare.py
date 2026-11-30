"""Download pinned official manifests and extensions, retaining hashes and metadata."""

import argparse
import hashlib
import json
import os
import urllib.request
from pathlib import Path

SHA = "21d0c1f4c0269396c3fec38691a400ca6ad68c46"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    hashes = {}
    for name in ["github", "jira", "notion"]:
        directory = args.output / name
        directory.mkdir()
        for file in ["manifest.yaml", "components.py", "metadata.yaml"]:
            url = f"https://raw.githubusercontent.com/airbytehq/airbyte/{SHA}/airbyte-integrations/connectors/source-{name}/{file}"
            with urllib.request.urlopen(url, timeout=30) as response:
                raw = response.read()
            (directory / file).write_bytes(raw)
            hashes[f"{name}/{file}"] = hashlib.sha256(raw).hexdigest()
    (args.output / "upstream.json").write_text(
        json.dumps(
            {"repository": "airbytehq/airbyte", "sha": SHA, "sha256": hashes}, indent=2
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
