#!/usr/bin/env python3
"""Turn one Zyte job into a small, versioned review feed for AgentFuse.

python -m scripts.export_review_feed --current items_5.json --previous items_4.json \\
    --history items_3.json --out output/feed/2026-11-30.json

The feed holds only mechanically clean facts with their official source and
check time. Nothing in it is approved: reviewState is always PENDING_REVIEW and
publicationApproved is always false. Page text is never copied, only short
excerpts. The same inputs always give byte-identical output.
"""

import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from agentfuse_crawlers.diagnostics import derive_outcome, publishable_events
from agentfuse_crawlers.source_lifecycle import load_lifecycle_registry
from agentfuse_crawlers.sources import load_sources, select_sources
from scripts.compare_exports import (
    IMPORTANT_TERMS, _price_lines, compare, read_jsonl, review_queue,
)

SCHEMA_VERSION = "agentfuse-review-feed-v1"
EXCERPT_CHARS = 280
DEFAULT_DAYS = 90
# A job that lost this share of the previous job's pages is a bad crawl.
MAX_FETCH_LOSS = 0.1
# Publishers whose terms restrict scraping and where the owner has not decided.
# Their facts stay visible to the reviewer but must not be published yet.
TERMS_PENDING_PROVIDERS = frozenset({"Cursor", "Lovable", "OpenRouter", "Replit"})
TERMS_PENDING_HOSTS = frozenset({"github.com"})
# GitHub's blog prints a date badge as the heading and the title below it.
BADGE_TITLE = re.compile(
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s?\d{1,2} "
    r"(?:Release|Improvement|Retired)", re.I)
# Lower-case topic tags that GitHub prints after each title.
COPILOT_TAGS = re.compile(r"(?: (?:copilot|client apps))+$")
BODY_TITLE_CUT = 100
RANDOM_GITHUB_ANCHOR = re.compile(r"^https://github\.com/.*#hd-[0-9a-f]+$")
VERSION_ONLY = re.compile(r"v?\d+(?:\.\d+)+\S*", re.I)
MAX_CLEAN_LABEL_WORDS = 6


class FeedError(ValueError):
    """The inputs cannot produce a trustworthy feed."""


def _short(text, limit=EXCERPT_CHARS):
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + "…"


def _digest(*parts):
    return hashlib.sha256("|".join(str(p or "") for p in parts).encode("utf-8")).hexdigest()[:24]


def _terms_review(row):
    """Why this source may not be published yet, or "none"."""
    excluded = {
        s["provider"] for s in load_sources()
        if load_lifecycle_registry()["overrides"].get(s["id"], {}).get("state") == "excluded"
    }
    if row["provider"] in TERMS_PENDING_PROVIDERS:
        return "owner_decision_pending"
    if urlsplit(row["source_url"]).hostname in TERMS_PENDING_HOSTS:
        return "owner_decision_pending"
    if row["provider"] in excluded:
        return "publisher_partly_excluded"
    return "none"


def _check_job(current, previous, cohort, allow_degraded):
    """One complete job, or no feed."""
    jobs = {(r.get("zyte_job_id"), r.get("run_started_at_utc"), r.get("deployment_revision"))
            for r in current.values()}
    if len(jobs) != 1:
        raise FeedError("Items come from more than one job")
    expected = {s["id"] for s in select_sources(None, cohort)}
    missing = expected - set(current)
    if missing:
        raise FeedError(f"Job has no Item for {len(missing)} sources: {sorted(missing)[:5]}")
    for sid in expected:
        source = next(s for s in load_sources() if s["id"] == sid)
        row = current[sid]
        if (row.get("provider"), row.get("category"), row.get("source_url")) != (
                source["provider"], source["category"], source["url"]):
            raise FeedError("Item does not match the source manifest: " + sid)
    if previous and not allow_degraded:
        shared = expected & set(previous)
        before = sum(derive_outcome(previous[s])["fetch_ok"] for s in shared)
        after = sum(derive_outcome(current[s])["fetch_ok"] for s in shared)
        if before and (before - after) / before > MAX_FETCH_LOSS:
            raise FeedError(f"Fetched pages fell from {before} to {after}; "
                            "check the job or pass --allow-degraded")
    return next(iter(jobs)), expected


def _source(row):
    outcome = derive_outcome(row)
    return {
        "sourceId": row["source_id"],
        "provider": row["provider"],
        "category": row["category"],
        "url": row["source_url"],
        "finalUrl": row.get("final_url") or None,
        "checkedAt": row.get("fetched_at_utc"),
        "fetchOk": outcome["fetch_ok"],
        "contentComplete": outcome["content_complete"],
        "factCount": outcome["publishable_fact_count"],
        "note": row.get("error") or None,
        "termsReview": _terms_review(row),
    }


def _changelog(row, since):
    if not derive_outcome(row)["facts_publishable"]:
        return
    for event in publishable_events(row):
        if event["published_at"] < since:
            continue
        if RANDOM_GITHUB_ANCHOR.search(event.get("permalink") or ""):
            continue  # Read before release ids were stable; re-crawl to include.
        title, excerpt = event["title"], event.get("excerpt") or ""
        if BADGE_TITLE.fullmatch(title):
            if not excerpt:
                continue
            title, excerpt = excerpt, ""
        elif (event.get("title_provenance") == "body_excerpt"
              and len(title) >= BODY_TITLE_CUT):
            # No published title and a cut first line: use the text itself.
            title = excerpt or title
        if row["source_id"] == "github_copilot_changelog":
            title = COPILOT_TAGS.sub("", title)
        headline = _short(title, 160)
        summary = _short(excerpt)
        if summary.rstrip("…").startswith(headline.rstrip("…")):
            summary = summary if len(summary) > len(headline) else ""
        yield {
            "id": event["event_id"],
            "sourceId": row["source_id"],
            "provider": row["provider"],
            "date": event["published_at"],
            "dateEvidence": event.get("date_evidence_text") or "",
            "title": headline,
            "titleIsExcerpt": event.get("title_provenance") == "body_excerpt",
            "version": event.get("version"),
            "excerpt": summary,
            "needsSummary": not summary and bool(VERSION_ONLY.fullmatch(headline)),
            "reviewFirst": bool(IMPORTANT_TERMS.search(f"{headline} {summary}")),
            "sourceUrl": event.get("permalink") or row["source_url"],
            "bodySha256": event.get("body_sha256"),
            "checkedAt": row.get("fetched_at_utc"),
            "termsReview": _terms_review(row),
        }


def _prices(row):
    if not derive_outcome(row)["facts_publishable"]:
        return
    for obs in row.get("pricing_observations") or []:
        if not obs.get("comparable_candidate"):
            continue
        label = obs["model_or_service"]
        yield {
            "id": obs["observation_id"],
            "sourceId": row["source_id"],
            "provider": row["provider"],
            "label": label,
            "labelNeedsReview": len(label.split()) > MAX_CLEAN_LABEL_WORDS,
            "section": obs.get("heading_context") or "",
            "column": obs.get("column_label") or "",
            "dimension": obs["price_dimension"],
            "amount": obs["normalized_amount_decimal"],
            "currency": obs["currency"],
            "currencyBasis": obs.get("currency_attribution"),
            "unit": obs["billing_unit"],
            "serviceMode": obs.get("service_mode"),
            "tier": obs.get("tier_or_plan"),
            "tierBasis": obs.get("tier_applicability"),
            "region": obs.get("region"),
            "regionBasis": obs.get("region_applicability"),
            "quote": _short(obs["raw_displayed_price"], 120),
            "sourceUrl": row["source_url"],
            "checkedAt": row.get("fetched_at_utc"),
            "pageComplete": derive_outcome(row)["content_complete"],
            "termsReview": _terms_review(row),
        }


def _doc(row):
    if not derive_outcome(row)["facts_publishable"]:
        return None
    return {
        "sourceId": row["source_id"],
        "provider": row["provider"],
        "title": _short(row.get("title"), 160),
        "description": _short(row.get("description")),
        "url": row.get("final_url") or row["source_url"],
        "checkedAt": row.get("fetched_at_utc"),
        "termsReview": _terms_review(row),
    }


def _seen_before(row, history):
    """The page now shows the same prices as an older crawl: it alternates.

    Regional pages, billing toggles and price experiments look like this.
    """
    lines = _price_lines(row.get("text") or "")
    return any(
        sid == row["source_id"] and _price_lines(old.get("text") or "") == lines
        for snapshot in history for sid, old in snapshot.items()
    )


def _changes(current, previous, history, expected):
    current = {k: v for k, v in current.items() if k in expected}
    previous = {k: v for k, v in previous.items() if k in expected}
    for entry in review_queue(current, previous, compare(current, previous)):
        row = current[entry["source_id"]]
        detail = {
            "added": entry.get("price_lines_added") or [],
            "removed": entry.get("price_lines_removed") or [],
            "previousAmount": entry.get("previous_amount_decimal"),
            "currentAmount": entry.get("current_amount_decimal"),
        }
        yield {
            "id": _digest(entry["source_id"], entry["change_type"],
                          entry.get("event_id") or entry.get("observation_id")
                          or entry.get("section_id"), row.get("content_sha256")),
            "sourceId": entry["source_id"],
            "provider": row["provider"],
            "category": row["category"],
            "kind": entry["change_type"],
            "confidence": entry.get("comparison_confidence") or "partial",
            "title": _short(entry.get("heading"), 160),
            "excerpt": _short(entry.get("evidence_excerpt")),
            "detail": {k: v for k, v in detail.items() if v},
            "alternatesWithOlderCrawl": (
                entry["change_type"] == "displayed_price_changed"
                and _seen_before(row, history)),
            "reviewFirst": entry.get("importance_hint") == "review_first",
            "sourceUrl": entry.get("section_url") or row["source_url"],
            "checkedAt": row.get("fetched_at_utc"),
            "termsReview": _terms_review(row),
        }


def _problems(current, expected):
    for sid in sorted(expected):
        row = current[sid]
        status = row["status"]
        if status == "rejected_redirect":
            kind, detail = "moved_off_site", row.get("redirect_review_target")
        elif status in {"source_quarantined", "source_retired",
                        "source_excluded_by_publisher_terms"}:
            kind, detail = "skipped", row.get("error")
        elif not derive_outcome(row)["fetch_ok"]:
            kind, detail = "unavailable", row.get("error")
        else:
            continue
        yield {"sourceId": sid, "provider": row["provider"], "category": row["category"],
               "kind": kind, "detail": detail or status, "url": row["source_url"]}


def build_feed(current, previous=None, history=(), *, cohort="priority",
               days=DEFAULT_DAYS, allow_degraded=False):
    previous = previous or {}
    (job_id, started, revision), expected = _check_job(
        current, previous, cohort, allow_degraded)
    since = (date.fromisoformat(started[:10]) - timedelta(days=days)).isoformat()
    rows = [current[sid] for sid in sorted(expected)]
    by_category = {c: [r for r in rows if r["category"] == c]
                   for c in ("changelog", "pricing", "documentation")}
    sections = {
        "sources": [_source(r) for r in rows],
        "changelog": sorted(
            (e for r in by_category["changelog"] for e in _changelog(r, since)),
            key=lambda e: (-date.fromisoformat(e["date"]).toordinal(), e["id"])),
        "prices": sorted(
            (p for r in by_category["pricing"] for p in _prices(r)),
            key=lambda p: (p["sourceId"], p["section"], p["label"], p["dimension"], p["id"])),
        "docs": [d for d in map(_doc, by_category["documentation"]) if d],
        "changes": sorted(_changes(current, previous, history, expected),
                          key=lambda c: (not c["reviewFirst"], c["sourceId"], c["id"])),
        "problems": list(_problems(current, expected)),
    }
    for name in ("changelog", "prices", "changes"):
        repeated = [i for i, n in Counter(x["id"] for x in sections[name]).items() if n > 1]
        if repeated:
            raise FeedError(f"Repeated ids in {name}: {repeated[:3]}")
    return {
        "schemaVersion": SCHEMA_VERSION,
        "reviewState": "PENDING_REVIEW",
        "publicationApproved": False,
        "job": {
            "jobId": job_id,
            "startedAt": started,
            "crawlerRevision": revision,
            "manifestSha256": rows[0].get("manifest_sha256"),
            "previousJobId": next(
                (r.get("zyte_job_id") for r in previous.values()), None),
        },
        "scope": {"cohort": cohort, "changelogSince": since},
        "counts": {name: len(values) for name, values in sections.items()},
        **sections,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--current", required=True, type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--history", nargs="*", default=[], type=Path,
                        help="Older exports, used to spot prices that alternate")
    parser.add_argument("--cohort", choices=["priority", "all"], default="priority")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    parser.add_argument("--allow-degraded", action="store_true")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.out.exists():
        raise SystemExit(f"Refusing to replace {args.out}")
    feed = build_feed(
        read_jsonl([args.current]),
        read_jsonl([args.previous]) if args.previous else {},
        [read_jsonl([path]) for path in args.history],
        cohort=args.cohort, days=args.days, allow_degraded=args.allow_degraded,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(feed, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"out": str(args.out), "bytes": args.out.stat().st_size,
                      **feed["counts"]}, indent=1))


if __name__ == "__main__":
    main()
