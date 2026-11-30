#!/usr/bin/env bash
# Usage: run.sh /absolute/new/private/output [--live-github] [--live-notion]
# Live Notion reuses the existing connection on the Kioku deployment via SSH.
set -euo pipefail
umask 077
poc_dir="$(cd "$(dirname "$0")" && pwd)"
poc_output="${1:?Provide a new absolute output directory}"
shift
case "$poc_output" in /*) ;; *) echo 'Output path must be absolute' >&2; exit 2;; esac
mkdir "$poc_output"
uv venv --python 3.12 "$poc_output/venv"
uv pip install --python "$poc_output/venv/bin/python" -r "$poc_dir/requirements.txt"
export DO_NOT_TRACK=1
# Official extensions from the pinned revision; enabled only inside this process.
export AIRBYTE_ENABLE_UNSAFE_CODE=true
"$poc_output/venv/bin/python" "$poc_dir/prepare.py" "$poc_output/manifests"
poc_status=0
"$poc_output/venv/bin/python" "$poc_dir/fixtures.py" --manifests "$poc_output/manifests" --output "$poc_output/fixtures" || poc_status=$?
for option in "$@"; do
 case "$option" in
  --live-github) provider=github;;
  --live-notion) provider=notion;;
  *) echo "Unknown option: $option" >&2; exit 2;;
 esac
 "$poc_output/venv/bin/python" "$poc_dir/probe.py" --manifests "$poc_output/manifests" --output "$poc_output/live" --provider "$provider" || poc_status=$?
done
exit "$poc_status"
