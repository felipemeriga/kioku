"""Manual read-only service replay; no gold, inference or production writes.

Requires an existing authorized SSH host. Server credentials never leave the
backend. This measures the deployed service, not MCP authentication or chat UX.
"""

import argparse
import hashlib
import json
import os
import shlex
import subprocess
from pathlib import Path
from uuid import UUID

from quality_metrics import stamp

REMOTE = r"""
import sys,json,time,hashlib,subprocess
from pathlib import Path
from db.client import get_supabase
from services import agent_memory as memory
payload=json.load(sys.stdin)
sb=get_supabase()
policy=payload["manifest"]["policy"]
print(json.dumps(dict(record_type="run",query_sha256=payload["query_sha256"],corpus_sha256=payload["manifest"]["corpus_sha256"],policy=policy,strategy=payload["strategy"],boundary="authorized read-only deployed service; no public MCP authentication or model generation",implementation={"agent_memory_sha256":hashlib.sha256(Path(memory.__file__).read_bytes()).hexdigest(),"runner_sha256":payload["runner_sha256"]})),flush=True)
def original_rows(result):
 return [] if result.get("originals_searched") is False else result.get("matches",[])
for case in payload["manifest"]["queries"]:
 started=time.perf_counter()
 row=dict(record_type="trial",case_id=case["case_id"],filters=case["filters"],status="ok",errors=[],records=[],evidence=[],activity=[],calls=[])
 filters=case["filters"]
 common=dict(user_id=payload["user_id"],allowed=[filters["folder"]],folder=filters["folder"],as_of=filters["as_of"],tz=filters.get("timezone","UTC"),from_date=filters.get("from_date"),through_date=filters.get("through_date"),query=case["question"],limit=policy["page_size"],order="relevance",strategy=payload["strategy"],evidence_mode="cached_preview")
 def attempt(stage, fn):
  begin=time.perf_counter()
  try:
   result=fn()
   if not isinstance(result,dict):raise ValueError("invalid_response")
   row["calls"].append(dict(stage=stage,status="ok",ms=(time.perf_counter()-begin)*1000))
   return result
  except Exception as exc:
   detail=getattr(exc,"detail",{})
   code=detail.get("code") if isinstance(detail,dict) else None
   row["status"]="error"
   row["errors"].append(dict(stage=stage,error_type=type(exc).__name__,code=code))
   row["calls"].append(dict(stage=stage,status="error",ms=(time.perf_counter()-begin)*1000))
   return {}
 if case["kind"]=="activity":
  after,before=memory.bounds(filters.get("from_date"),filters.get("through_date"),filters["as_of"],filters.get("timezone","UTC"))
  offset=0
  for page in range(policy["activity_pages"]):
   result=attempt("activity",lambda:memory.journal_activity(sb,payload["user_id"],[filters["folder"]],after,before,filters.get("timezone","UTC"),limit=50,offset=offset))
   row["activity"].extend(result.get("days",[]))
   row["activity_inventory_limited"]=row.get("activity_inventory_limited",False) or result.get("inventory_limited",False)
   if not result.get("has_more"):break
   offset=result["next_offset"]
  else:row["activity_inventory_limited"]=True
 else:
  discovered=attempt("discovery",lambda:memory.search_memory(sb,**common))
  row["discovery"]=discovered
  buckets=[original_rows(discovered)]
  if discovered.get("originals_searched") is False:
   sessions=list(dict.fromkeys(h["session_id"] for h in discovered.get("journal_hints",[])))[:policy["session_followups"]]
   for session in sessions:
    response=attempt("selected_session",lambda:memory.search_memory(sb,session=session,**common))
    buckets.append(original_rows(response))
  # Fixed round-robin: no relevance scores or gold consulted across sessions.
  seen=set()
  for rank in range(policy["page_size"]):
   for bucket in buckets:
    if rank>=len(bucket):continue
    candidate=bucket[rank]
    key=(candidate.get("session_id"),candidate.get("event_id"))
    if key in seen:continue
    seen.add(key);row["records"].append(candidate)
    if len(row["records"])>=policy["rank_budget"]:break
   if len(row["records"])>=policy["rank_budget"]:break
  for candidate in row["records"][:policy["reads"]]:
   if not candidate.get("reference"):continue
   result=attempt("evidence",lambda:memory.read_memory(sb,payload["user_id"],[filters["folder"]],candidate["reference"],before=1,after=1,char_limit=policy["read_chars"]))
   row["evidence"].extend({**e,"folder_id":result.get("folder_id"),"session_id":result.get("session_id")} for e in result.get("evidence",[]))
 row["latency_ms"]=(time.perf_counter()-started)*1000
 print(json.dumps(row,default=str),flush=True)
print(json.dumps(dict(record_type="completion",cases=len(payload["manifest"]["queries"]))),flush=True)
"""


def run(args):
    raw = args.queries.read_bytes()
    if hashlib.sha256(raw).hexdigest() != args.sha256:
        raise ValueError("Sealed query manifest changed")
    manifest = json.loads(raw)
    cases = manifest["queries"]
    if not 1 <= len(cases) <= 100 or len({c["case_id"] for c in cases}) != len(cases):
        raise ValueError("Expected 1-100 unique cases")
    for case in cases:
        if set(case["filters"]) - {
            "folder",
            "as_of",
            "timezone",
            "from_date",
            "through_date",
        }:
            raise ValueError("Unsupported service replay filter")
        UUID(case["filters"]["folder"])
        stamp(case["filters"]["as_of"])
        if case["kind"] not in {"activity", "original"} or len(case["question"]) > 2000:
            raise ValueError("Invalid kind/question")
    policy = manifest["policy"]
    limits = {
        "page_size": (1, 50),
        "rank_budget": (1, 50),
        "session_followups": (0, 3),
        "reads": (0, 3),
        "read_chars": (1000, 8000),
        "activity_pages": (1, 10),
    }
    if any(
        type(policy[k]) is not int or not lo <= policy[k] <= hi
        for k, (lo, hi) in limits.items()
    ):
        raise ValueError("Policy exceeds bounded replay limits")
    payload = {
        "manifest": manifest,
        "query_sha256": args.sha256,
        "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "user_id": str(UUID(args.user_id)),
        "strategy": args.strategy,
    }
    with (
        os.fdopen(
            os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
        ) as out,
        os.fdopen(
            os.open(
                str(args.output) + ".stderr",
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            ),
            "w",
        ) as err,
    ):
        subprocess.run(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=6",
                args.host,
                "docker exec -i kioku-backend python -c " + shlex.quote(REMOTE),
            ],
            input=json.dumps(payload),
            text=True,
            stdout=out,
            stderr=err,
            check=True,
            timeout=args.timeout_seconds,
        )
    rows = [json.loads(line) for line in args.output.read_text().splitlines()]
    if rows[-1].get("record_type") != "completion" or rows[-1]["cases"] != len(cases):
        raise ValueError("Replay incomplete; keep the failed receipt")
    print(
        json.dumps(
            {
                "cases": len(cases),
                "errors": sum(r.get("status") == "error" for r in rows),
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queries", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    for name in ["sha256", "user-id", "host"]:
        parser.add_argument("--" + name, required=True)
    parser.add_argument(
        "--strategy", choices=["original", "journal_guided"], default="original"
    )
    parser.add_argument("--timeout-seconds", type=int, default=900)
    run(parser.parse_args())
