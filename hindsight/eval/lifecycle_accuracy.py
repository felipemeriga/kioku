"""Manual blind chat evaluation against separately frozen lifecycle evidence.

Cases and answers stay outside the checkout. This runner never sends the gold
facts to chat and never equates a keyword hit with factual accuracy. Reviewers
grade the saved claims against Git, deployment and original-record evidence.
"""

import argparse
import hashlib
import json
import os
import random
import time
from pathlib import Path
from uuid import uuid4

import httpx


def run_case(client, case, *, model, deadline=180):
    created = client.post("/api/conversations")
    created.raise_for_status()
    conversation = created.json()["id"]
    started = time.monotonic()
    result = {
        "case_id": case["id"],
        "question": case["question"],
        "conversation_id": conversation,
        "answer": "",
        "frames": [],
        "errors": [],
        "first_token_seconds": None,
        "cleanup_ok": False,
    }
    try:
        # Only the question and ordinary product settings enter the model context.
        body = {
            "conversation_id": conversation,
            "turn_id": str(uuid4()),
            "content": case["question"],
            "model": model,
            "mode": "agentic",
            "reasoning_effort": "low",
            "debug": True,
            "scope_folder_id": case["scope_folder_id"],
            "timezone": case.get("timezone", "America/Sao_Paulo"),
        }
        with client.stream("POST", "/api/chat", json=body) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                elapsed = time.monotonic() - started
                if elapsed > deadline:
                    raise TimeoutError("Evaluation wall deadline exceeded")
                if not line.startswith("data: "):
                    continue
                frame = json.loads(line[6:])
                result["frames"].append({**frame, "elapsed_seconds": round(elapsed, 3)})
                if frame.get("token"):
                    if result["first_token_seconds"] is None:
                        result["first_token_seconds"] = round(elapsed, 3)
                    result["answer"] += frame["token"]
                if isinstance(frame.get("replace"), str):
                    # Match the actual UI: terminal publication can replace a draft.
                    result["answer"] = frame["replace"]
                if frame.get("error"):
                    result["errors"].append(frame["error"])
        if not result["answer"].strip():
            result["errors"].append("empty_answer")
    except (httpx.HTTPError, TimeoutError, ValueError) as exc:
        # Exception bodies can contain credentials or request text; save only type.
        result["errors"].append(type(exc).__name__)
    finally:
        result["total_seconds"] = round(time.monotonic() - started, 3)
        try:
            deleted = client.delete("/api/conversations/" + conversation)
            result["cleanup_ok"] = deleted.status_code in {200, 204, 404}
        except httpx.HTTPError:
            pass
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--session-file", required=True, type=Path)
    parser.add_argument("--base-url", default="https://kioku.merigafy.com")
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--seed", type=int, default=20261129)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    cases = json.loads(args.cases.read_text())
    if len({c["id"] for c in cases}) != len(cases):
        parser.error("case IDs must be unique")
    fingerprint = hashlib.sha256(args.cases.read_bytes()).hexdigest()
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    rows_path = args.output / "answers.jsonl"
    existing = (
        [json.loads(line) for line in rows_path.read_text().splitlines()]
        if rows_path.exists()
        else []
    )
    if any(
        row["cases_sha256"] != fingerprint or row["model"] != args.model
        for row in existing
    ):
        parser.error("cannot resume with changed cases or model")
    completed = {(row["case_id"], row["repeat"]) for row in existing}
    schedule = [(case, repeat) for repeat in range(args.repeats) for case in cases]
    random.Random(args.seed).shuffle(schedule)
    for case, repeat in schedule:
        if (case["id"], repeat) in completed:
            continue
        session = json.loads(args.session_file.read_text())
        with httpx.Client(
            base_url=args.base_url,
            headers={"Authorization": "Bearer " + session["access_token"]},
            timeout=httpx.Timeout(180, connect=15),
            follow_redirects=False,
        ) as client:
            result = run_case(client, case, model=args.model)
        result.update(repeat=repeat, cases_sha256=fingerprint, model=args.model)
        with rows_path.open("a") as output:
            output.write(json.dumps(result, ensure_ascii=False) + "\n")
            output.flush()
            os.fsync(output.fileno())
        print(
            json.dumps(
                {
                    k: result[k]
                    for k in [
                        "case_id",
                        "repeat",
                        "first_token_seconds",
                        "total_seconds",
                        "errors",
                        "cleanup_ok",
                    ]
                }
            ),
            flush=True,
        )
        if not result["cleanup_ok"]:
            raise RuntimeError("Stop: isolated test conversation requires cleanup")


if __name__ == "__main__":
    main()
