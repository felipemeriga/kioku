"""Optional semantic candidate discovery; Kioku reauthorizes and reads every source."""

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
from uuid import UUID

import httpx
from dateutil.parser import isoparse

log = logging.getLogger(__name__)


def configured():
    return bool(os.getenv("HINDSIGHT_URL") and os.getenv("HINDSIGHT_API_KEY"))


def bank_name(user_id, folder_id, kind="journal"):
    owner, folder = str(UUID(user_id)), str(UUID(folder_id))
    aliases = json.loads((os.getenv("HINDSIGHT_FOLDER_BANKS") or "{}"))
    grant = aliases.get(folder)
    if grant and grant.get("owner_id") == owner:
        return grant[kind]
    return f"kioku-{owner}-{folder}" + ("-originals" if kind == "original" else "")


@lru_cache(maxsize=4)
def transport(url, key):
    return httpx.Client(
        base_url=url.rstrip("/"),
        headers={"Authorization": "Bearer " + key},
        timeout=httpx.Timeout(20, connect=1),
        limits=httpx.Limits(max_connections=8),
    )


def within(value, after, before):
    try:
        instant = isoparse(value)
        return (
            instant.tzinfo is not None
            and (not after or instant >= isoparse(after))
            and (not before or instant < isoparse(before))
        )
    except (TypeError, ValueError):
        return False


def candidates(user_id, scope, query, after, before, *, originals=True, journals=True):
    if not configured() or not query.strip():
        return [], {"status": "disabled"}
    # A bounded fanout never silently claims an exhaustive repository history.
    selected = list(scope)[:2]
    requests = [
        (fid, kind, bank_name(user_id, fid, kind))
        for fid in selected
        for kind, enabled in [("original", originals), ("journal", journals)]
        if enabled
    ]
    client = transport(os.environ["HINDSIGHT_URL"], os.environ["HINDSIGHT_API_KEY"])

    def fetch(request):
        fid, kind, bank = request
        body = {
            "query": query,
            "types": ["world", "experience"],
            "budget": "low",
            "max_tokens": 2000,
            "include": {"entities": None},
        }
        if kind == "journal" and os.getenv("HINDSIGHT_INCLUDE_OBSERVATIONS") == "true":
            body["types"].append("observation")
            body["include"] = {"entities": None, "source_facts": {"max_tokens": 2500}}
        if after and before:
            body["temporal_window"] = {"start": after, "end": before}
        try:
            response = client.post(f"/v1/default/banks/{bank}/memories/recall", json=body)
            if response.status_code == 404:
                return [], "not_indexed"
            response.raise_for_status()
            payload = response.json()
            rows = []
            source_facts = payload.get("source_facts") or {}
            expanded = []
            for fact in payload["results"]:
                if fact.get("type") == "observation":
                    if kind == "journal":
                        expanded.extend(
                            source_facts[fid]
                            for fid in fact.get("source_fact_ids") or []
                            if fid in source_facts
                        )
                else:
                    expanded.append(fact)
            for fact in expanded:
                meta = fact.get("metadata") or {}
                if (
                    meta.get("folder_id") == fid
                    and meta.get("source_kind") == kind
                    and fact.get("type") in {"world", "experience"}
                ):
                    rows.append(fact)
            return rows, "ready"
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            # Never log source content, credentials or provider error bodies.
            log.warning("hindsight recall unavailable bank=%s", bank)
            return [], "unavailable"

    with ThreadPoolExecutor(max_workers=4) as pool:
        pages = list(pool.map(fetch, requests))
    return [fact for facts, _ in pages for fact in facts], {
        "status": "ready" if any(status == "ready" for _, status in pages) else "unavailable",
        "searched_folder_ids": selected,
        "coverage_complete": False,
        "scope_limited": len(scope) > len(selected),
        "unavailable_banks": sum(status == "unavailable" for _, status in pages),
        "originals_searched": any(
            request[1] == "original" and page[1] == "ready"
            for request, page in zip(requests, pages, strict=True)
        ),
    }


def discover(
    sb,
    user_id,
    scope,
    query,
    after,
    before,
    tz,
    *,
    as_of=None,
    session=None,
    limit=10,
    memory_sources="all",
):
    from services.agent_memory import encode_reference, lexical_terms, provenance, recorded_local

    selected_scope = scope
    if len(scope) > 2:
        aliases = json.loads((os.getenv("HINDSIGHT_FOLDER_BANKS") or "{}"))
        indexed = {fid for fid, grant in aliases.items() if grant.get("owner_id") == user_id}
        try:
            indexed.update(
                row["folder_id"]
                for row in sb.rpc(
                    "hindsight_indexed_folders", {"p_user_id": user_id, "p_folder_ids": list(scope)}
                )
                .execute()
                .data
                or []
            )
        except Exception:
            pass
        selected_scope = {
            fid: scope[fid]
            for fid in sorted(
                scope,
                key=lambda fid: (scope[fid].casefold() not in query.casefold(), fid not in indexed),
            )
            if fid in indexed
        }
    facts, coverage = candidates(
        user_id,
        selected_scope,
        query,
        after,
        before,
        originals=bool(as_of) or memory_sources != "journals",
        journals=not as_of and memory_sources != "originals",
    )
    coverage["scope_limited"] = coverage.get("scope_limited", False) or len(selected_scope) < len(
        scope
    )
    raw = [fact for fact in facts if fact["metadata"]["source_kind"] == "original"]
    wanted = list(dict.fromkeys(fact["metadata"].get("source_event_id") for fact in raw))[:40]
    events = {}
    sessions = {}
    objects = {}
    if wanted:
        rows = (
            sb.table("agent_evidence_events")
            .select("*")
            .eq("user_id", user_id)
            .in_("folder_id", list(scope))
            .in_("event_id", wanted)
            .eq("displayable", True)
            .eq("inherited", False)
            .limit(80)
            .execute()
            .data
            or []
        )
        events = {(row["session_id"], row["event_id"]): row for row in rows}
        ids = list({row["session_id"] for row in rows})
        if ids:
            sessions = {
                row["id"]: row
                for row in sb.table("agent_evidence_sessions")
                .select("id,folder_id,native_session_id,agent")
                .eq("user_id", user_id)
                .in_("folder_id", list(scope))
                .in_("id", ids)
                .is_("deleted_at", "null")
                .limit(80)
                .execute()
                .data
                or []
            }
            objects = {
                (row["session_id"], row["object_id"]): row["sha256"]
                for row in sb.table("agent_evidence_objects")
                .select("session_id,object_id,sha256")
                .eq("user_id", user_id)
                .in_("session_id", ids)
                .in_("object_id", list({row["object_id"] for row in rows}))
                .not_.is_("committed_revision", "null")
                .limit(1000)
                .execute()
                .data
                or []
            }
    matches = []
    seen = set()
    for fact in raw:
        meta = fact["metadata"]
        event = events.get((meta.get("session_id"), meta.get("source_event_id")))
        if (
            not event
            or event["session_id"] not in sessions
            or event["folder_id"] != meta["folder_id"]
        ):
            continue
        if str(event.get("parser_version", 1)) != meta.get("source_parser_version", "1"):
            continue
        archive = sessions[event["session_id"]]
        if session and not (
            archive["id"].startswith(session) or archive["native_session_id"].startswith(session)
        ):
            continue
        if objects.get((event["session_id"], event["object_id"])) != meta.get(
            "source_object_sha256"
        ) or not within(event["event_at"], after, before):
            continue
        try:
            start = int(meta["char_start"])
            length = min(int(meta["char_length"]), 1400)
            if start < 0 or length < 1 or start + length > event["content_length"]:
                continue
        except (ValueError, TypeError, KeyError):
            continue
        key = (event["folder_id"], event["event_id"], start)
        if key in seen:
            continue
        seen.add(key)
        preview = event.get("content_preview") or ""
        excerpt = preview[start : start + length] if start + length <= len(preview) else ""
        ref = encode_reference(
            {
                "v": 1,
                "owner": user_id,
                "folder": event["folder_id"],
                "session": archive["id"],
                "event": event["event_id"],
                "start": start,
                "length": length,
                "after": after,
                "before": before,
                "timezone": tz,
            }
        )
        matches.append(
            {
                "reference": ref,
                "repository": scope[event["folder_id"]],
                "folder_id": event["folder_id"],
                "session_id": archive["id"],
                "native_session_id": archive["native_session_id"],
                "agent": archive["agent"],
                "event_id": event["event_id"],
                "record_sequence": event["record_sequence"],
                "recorded_at": event["event_at"],
                "recorded_local": recorded_local(event["event_at"], tz),
                "role": event["role"],
                "event_type": event["event_type"],
                "source_truncated": event.get("source_truncated", False),
                "provenance": provenance(event, excerpt) if excerpt else "original_locator",
                "excerpt": excerpt,
                "requires_evidence_read": not bool(excerpt),
                "retrieval": "semantic_graph",
                "matched_terms": [],
            }
        )
        if len(matches) >= limit:
            break
    # Generated facts are navigation hints only. Return canonical journal text,
    # and reject superseded revisions before exposing a reported claim.
    hints = []
    extra_hints = []
    journal_archives = {}
    seen_entries = set()
    seen_days = set()
    for fact in facts:
        meta = fact["metadata"]
        if meta["source_kind"] != "journal" or as_of:
            continue
        day = meta.get("journal_date")
        fid = meta["folder_id"]
        if (fid, day) in seen_days or len(seen_days) >= 3:
            continue
        seen_days.add((fid, day))
        current = (
            sb.table("agent_journal_days")
            .select("content_sha256")
            .eq("user_id", user_id)
            .eq("folder_id", fid)
            .eq("journal_date", day)
            .limit(1)
            .execute()
            .data
            or []
        )
        if not current or current[0]["content_sha256"] != meta.get("source_sha256"):
            continue
        entries = (
            sb.table("agent_journal_search_entries")
            .select("entry_id,session_id,agent,title,summary,body,captured_at")
            .eq("user_id", user_id)
            .eq("folder_id", fid)
            .eq("journal_date", day)
            .limit(1000)
            .execute()
            .data
            or []
        )
        # A day can contain the request, experiment and later result. Rank with
        # all retrieved facts for that exact revision, not only its first fact.
        terms = set(
            lexical_terms(
                [
                    query,
                    *[
                        related["text"]
                        for related in facts
                        if related["metadata"].get("source_kind") == "journal"
                        and related["metadata"].get("folder_id") == fid
                        and related["metadata"].get("journal_date") == day
                        and related["metadata"].get("source_sha256") == meta.get("source_sha256")
                    ],
                ]
            )
        )
        entries.sort(
            key=lambda entry: len(
                terms
                & set(lexical_terms([entry["title"], entry.get("summary") or "", entry["body"]]))
            ),
            reverse=True,
        )
        day_hints = []
        for entry in entries[:2]:
            if entry["entry_id"] in seen_entries or not within(entry["captured_at"], after, before):
                continue
            archive_key = (fid, entry["session_id"], entry["agent"])
            if archive_key not in journal_archives:
                journal_archives[archive_key] = (
                    sb.table("agent_evidence_sessions")
                    .select("id")
                    .eq("user_id", user_id)
                    .eq("folder_id", fid)
                    .eq("native_session_id", entry["session_id"])
                    .eq("agent", entry["agent"])
                    .is_("deleted_at", "null")
                    .limit(2)
                    .execute()
                    .data
                    or []
                )
            archive = journal_archives[archive_key]
            if session and not (
                entry["session_id"].startswith(session)
                or any(row["id"].startswith(session) for row in archive)
            ):
                continue
            seen_entries.add(entry["entry_id"])
            day_hints.append(
                {
                    "source_kind": "journal_report",
                    "source_sha256": meta["source_sha256"],
                    "folder_id": fid,
                    "repository": scope[fid],
                    "session_id": archive[0]["id"] if len(archive) == 1 else entry["session_id"],
                    "archive_session_ids": [row["id"] for row in archive],
                    "originals_available": bool(archive),
                    "entry_id": entry["entry_id"],
                    "journal_date": day,
                    "native_session_id": entry["session_id"],
                    "agent": entry["agent"],
                    "title": entry["title"],
                    "summary_excerpt": "\n\n".join(
                        text for text in [entry.get("summary"), entry["body"]] if text
                    )[:2500],
                    "captured_at": entry["captured_at"],
                    "follow_up_as_of": datetime.now(timezone.utc).isoformat(),
                }
            )
        # Cover each retrieved day before spending another slot on the same
        # day's cumulative report. Later updates must not disappear behind duplicates.
        hints.extend(day_hints[:1])
        extra_hints.extend(day_hints[1:])
    return {
        "matches": matches,
        "journal_hints": (hints + extra_hints)[:4],
        "semantic_memory": coverage,
    }
