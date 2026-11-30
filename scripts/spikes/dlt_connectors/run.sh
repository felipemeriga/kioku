#!/usr/bin/env bash
# Usage: run.sh /absolute/private/output-directory [--live-github]
# Optional live Notion probe uses the existing Kioku deployment connection:
# <output>/venv/bin/python live_notion.py --sources <output>/verified-sources --output <output>/results
set -euo pipefail
umask 077
poc_dir="$(cd "$(dirname "$0")" && pwd)"
poc_output="${1:?Provide a new absolute output directory}"
shift
case "$poc_output" in /*) ;; *) echo 'Output path must be absolute' >&2; exit 2;; esac
mkdir "$poc_output"
git clone --filter=blob:none --no-checkout https://github.com/dlt-hub/verified-sources.git "$poc_output/verified-sources"
git -C "$poc_output/verified-sources" checkout --detach 77333016a2037bc9a95d54942cdf46ed2a117133
uv venv --python 3.10 "$poc_output/venv"
uv pip install --python "$poc_output/venv/bin/python" -r "$poc_dir/requirements.txt"
export RUNTIME__DLTHUB_TELEMETRY=false
"$poc_output/venv/bin/python" "$poc_dir/run.py" --sources "$poc_output/verified-sources" --output "$poc_output/results" "$@"
