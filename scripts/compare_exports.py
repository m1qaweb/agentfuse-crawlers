#!/usr/bin/env python3
"""Offline versioned evidence export + review queue. No database or LLM writes.

python -m scripts.compare_exports --current output/today/*.jsonl --previous output/yesterday/*.jsonl --out-dir output/review
python -m scripts.compare_exports --current output/changelogs.jsonl --out-dir output/review

The first snapshot is ONLY a baseline; page/section changes are NOT verified releases.
"""

import argparse
import csv
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from agentfuse_crawlers.sources import (
    VALID_COHORTS as COHORTS, load_proven_source_ids, load_sources, select_sources,
)
from agentfuse_crawlers.rate_units import PRICE_MARKER
from agentfuse_crawlers.run_context import manifest_sha256

STATUS_FIELDS = [
    'source_id', 'provider', 'category', 'source_cohort', 'status',
    'fetch_ok', 'content_complete', 'facts_publishable', 'publishable_fact_count',
    'http_status', 'fetched_at_utc', 'source_url', 'final_url',
    'word_count', 'content_sha256', 'text_truncated',
    'sections_truncated', 'tables_truncated', 'review_status', 'error',
]
CHANGE_FIELDS = [
    'source_id', 'provider', 'category', 'change_type', 'comparison_confidence',
    'typed_comparison', 'previous_hash', 'current_hash', 'fetched_at_utc', 'source_url', 'review_status',
]
SECTION_FIELDS = [
    'source_id', 'provider', 'category', 'change_type', 'comparison_confidence', 'section_id',
    'heading', 'date_candidate', 'section_url', 'importance_hint',
    'review_status',
]
IMPORTANT_TERMS = re.compile(
    r'\b(deprecat\w*|sunset|retir\w*|security|vulnerabilit\w*|generally available|'
    r'price|pricing|rate limit|new model|model release|API breaking|mcp|'
    r'context window|compatibility|migration)\b', re.I
)


def read_jsonl(paths):
    """Read both Zyte Dashboard JSON-array downloads and JSON Lines exports.

    Keep the latest record, including failures, rather than hiding them behind
    an older successful snapshot. JSON-array support is necessary because the
    Zyte UI defaults to JSON, not JSONL.
    """
    rows = {}
    for path in paths:
        with open(path, encoding='utf-8-sig') as handle:
            first = handle.read(1)
            while first and first.isspace():
                first = handle.read(1)
            handle.seek(0)
            if first == '[':
                items = json.load(handle)
                if not isinstance(items, list):
                    raise ValueError(f'Invalid JSON array in {path}')
            else:
                items = []
                for line_no, line in enumerate(handle, 1):
                    if not line.strip():
                        continue
                    try:
                        items.append(json.loads(line))
                    except json.JSONDecodeError as exc:
                        raise ValueError(f'Invalid JSON at {path}:{line_no}') from exc
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get('source_id'), str):
                    raise ValueError(f'Invalid item in {path}: no source_id')
                source_id = item['source_id']
                old_item = rows.get(source_id)
                if old_item and item.get('run_started_at_utc'):
                    # Repeating an Item within one job must be visible rather
                    # than silently hiding an exporter/crawler duplicate.
                    same_run_start = (
                        old_item.get('run_started_at_utc')
                        == item.get('run_started_at_utc')
                    )
                    same_job = (
                        old_item.get('zyte_job_id')
                        == item.get('zyte_job_id')
                    )
                    if same_run_start and same_job:
                        raise ValueError(
                            f'Duplicate source Item in one Zyte job: {source_id}'
                        )
                if (source_id not in rows or item.get('fetched_at_utc', '') >=
                        rows[source_id].get('fetched_at_utc', '')):
                    rows[source_id] = item
    return rows



def _declared_run_cohort(current):
    """The requested job cohort when every Item agrees on one; else None."""
    declarations = {row.get("requested_cohort") for row in current.values()}
    if len(declarations) == 1 and declarations <= COHORTS:
        return next(iter(declarations))
    return None


SPIDER_CATEGORIES = {
    "official_sources": None,
    "official_documentation": "documentation",
    "official_pricing": "pricing",
    "official_changelogs": "changelog",
}


def _job_scope(current, categories, cohort):
    """Full selection of an un-batched job, so missing Items are visible.

    Returns None when the Items do not identify a job whose declared
    selection size matches the manifest's (e.g. limit/offset batches).
    """
    if cohort is None:
        return None
    jobs = {}
    for row in current.values():
        jobs.setdefault(row.get("spider_name"), set()).add(row.get("selection_source_count"))
    scope = []
    for spider, counts in jobs.items():
        if spider not in SPIDER_CATEGORIES or len(counts) != 1:
            return None
        selected = select_sources(SPIDER_CATEGORIES[spider], cohort)
        if len(selected) != next(iter(counts)):
            return None
        scope += [s for s in selected if s['category'] in categories]
    return scope or None


def _run_provenance(current, manifest):
    """Report (never enforce) whether Items come from this manifest revision."""
    hashes = {row.get("manifest_sha256") for row in current.values()} - {None, ""}
    if not hashes:
        return "legacy_unrecorded"
    if hashes == {manifest_sha256(manifest)}:
        return "matches_current_manifest"
    return "different_manifest_revision"

def _healthy(row):
    """Only comparable evidence; a short excerpt is not the full document."""
    if row.get("status") != "captured" or not row.get("content_sha256"):
        return False
    if row.get('category') == 'pricing' and row.get('pricing_evidence_schema') == '1.0':
        return bool(
            row.get('pricing_inventory_complete')
            and row.get('pricing_comparable_candidate_count', 0) > 0
            and not row.get('pricing_evidence_lost_to_item_budget')
        )
    if row.get("category") == "changelog" and row.get("release_events_schema") == "1.1":
        return bool(
            row.get("release_window_complete")
            # Reject even a mislabelled captured Item when a GitHub UI
            # error placeholder may have hidden or corrupted release cards.
            and not row.get("release_github_ui_error_placeholder_count", 0)
            and not row.get("release_event_evidence_lost")
            and not row.get("release_event_identity_collision")
            and not row.get("release_recent_body_loss_count", 0)
            and not any(e.get("body_text_truncated")
                        for e in row.get("release_events", []))
        )
    return bool(
        not row.get("text_truncated")
        and not (row.get("category") == "pricing" and row.get("tables_truncated"))
        and not (row.get("category") in {"documentation", "changelog"}
                 and row.get("sections_truncated"))
        and not any(x.get("excerpt_truncated") for x in row.get("sections", []))
        and not row.get("release_events_truncated")
        and not row.get("release_event_identity_collision")
        and not any(x.get("body_text_truncated") for x in row.get("release_events", []))
    )


USABLE_STATUSES = {"captured", "partial_capture", "needs_review"}


def _usable(row):
    """Fetched official text that can be diffed, even if imperfect."""
    return bool(row and row.get("status") in USABLE_STATUSES
                and row.get("content_sha256"))


def _confidence(curr, old):
    return "full" if _healthy(curr) and _healthy(old) else "partial"


# Items written before this field existed used the same text extraction.
FIRST_TEXT_REVISION = 'visible_text_v1'


def _same_page(row, old):
    """Same official page, read with the same text extraction.

    Enough to compare page text, whatever happened to the typed parsers.
    """
    if not old:
        return False
    identity = ("source_id", "provider", "category", "source_url",
                "schema_version", "source_format", "markdown_source_url")
    return bool(
        all(row.get(k) == old.get(k) for k in identity)
        and row.get("text_extraction_revision", FIRST_TEXT_REVISION)
            == old.get("text_extraction_revision", FIRST_TEXT_REVISION)
    )


def _compatible_source(row, old):
    """Same page and same typed parsers: prices, events and scope compare.

    A changed typed parser resets only the typed baseline, so it can never
    look like a vendor change; page text is compared separately.
    """
    if not old:
        return False
    identity = (
        "source_id", "provider", "category", "source_url",
        "schema_version", "release_events_schema",
        "release_identity_revision",
        "pricing_evidence_schema", "pricing_parser_revision",
        "pricing_table_window_start", "pricing_table_window_limit",
        "documentation_evidence_schema",
        "documentation_parser_revision", "documentation_profile_sha256",
        "documentation_product_scope", "source_format", "markdown_source_url",
    )
    return all(row.get(k) == old.get(k) for k in identity)


def compare(current, previous):
    """Conservative page-level diff, preserving legacy change categories."""
    changes = []
    for source_id, item in sorted(current.items()):
        old = previous.get(source_id)
        new_hash = item.get('content_sha256') or ''
        old_hash = (old.get('content_sha256') or '') if old else ''
        if not _usable(item):
            kind = 'not_captured'
        elif not _usable(old):
            kind = 'new_baseline'
        elif not _same_page(item, old):
            # A moved URL or different text extraction needs a fresh baseline.
            kind = 'new_baseline'
        elif old_hash != new_hash:
            kind = 'page_text_changed'
        else:
            kind = 'unchanged'
        changes.append({
            'source_id': source_id,
            'provider': item.get('provider', ''),
            'category': item.get('category', ''),
            'change_type': kind,
            'comparison_confidence': (
                _confidence(item, old) if kind in ('page_text_changed', 'unchanged') else ''
            ),
            'typed_comparison': (
                '' if kind not in ('page_text_changed', 'unchanged')
                else 'compared' if _compatible_source(item, old)
                else 'baseline_reset_parser_changed'
            ),
            'previous_hash': old_hash,
            'current_hash': new_hash,
            'fetched_at_utc': item.get('fetched_at_utc', ''),
            'source_url': item.get('source_url', ''),
            'review_status': 'unverified',
        })
    return changes




def _official_undated_version_window(row):
    """Safe to compare version IDs, never to infer publish dates or trust facts."""
    from agentfuse_crawlers.markdown_releases import MARKDOWN_ALTERNATES

    source_id = row.get("source_id")
    return bool(
        source_id in MARKDOWN_ALTERNATES
        and row.get("source_url")
        and row.get("markdown_source_url") == MARKDOWN_ALTERNATES[source_id]
        and row.get("source_format") == "official_markdown"
        and row.get("release_events_schema") == "1.1"
        and row.get("status") == "needs_review"
        and row.get("error") == "release_events_missing_publication_dates"
        and row.get("release_window_complete")
        and row.get("release_order_basis") == "numeric_versions_no_date_inference"
        and row.get("release_dated_event_count") == 0
        and not row.get("release_event_evidence_lost")
        and not row.get("release_event_identity_collision")
        and not row.get("release_recent_body_loss_count", 0)
        and all(event.get("version") and event.get("published_at") is None
                for event in row.get("release_events", []))
    )


def _event_content(event):
    return event.get('title'), event.get('published_at'), event.get('body_sha256')


def _release_diffs(current, previous):
    """Observations, NEVER claims that a release was published today.

    Both snapshots must use the same event schema and be comparable. An
    untrusted layout/date or first-ever event scan is only a baseline.
    """
    changes = []
    for source_id, curr in sorted(current.items()):
        old = previous.get(source_id)
        if not old or curr.get('category') != 'changelog':
            continue
        version_only = (
            _official_undated_version_window(curr)
            and _official_undated_version_window(old)
        )
        if (curr.get('release_events_schema') not in {'1.0', '1.1'}
                or old.get('release_events_schema') != curr.get('release_events_schema')
                or not ((_usable(curr) and _usable(old)) or version_only)):
            continue
        if (not _compatible_source(curr, old)
                or curr.get("release_github_ui_error_placeholder_count")
                or old.get("release_github_ui_error_placeholder_count")):
            continue
        confidence = _confidence(curr, old)
        clipped = {x['event_id'] for row in (curr, old)
                   for x in row.get('release_events', []) if x.get('body_text_truncated')}
        colliding = {
            event_id for row in (curr, old)
            for event_id, count in Counter(
                x['event_id'] for x in row.get('release_events', [])
            ).items() if count > 1
        }
        previous_events = {x['event_id']: x for x in old.get('release_events', [])}
        previous_content = {_event_content(x) for x in old.get('release_events', [])}
        for event in curr.get('release_events', []):
            if event['event_id'] in colliding or event['event_id'] in clipped:
                continue
            former = previous_events.get(event['event_id'])
            if former is None and _event_content(event) in previous_content:
                continue  # Same entry under a new id: the id moved, not the release.
            if (former is not None
                    and event['body_sha256'] == former.get('body_sha256')
                    and event.get('published_at') == former.get('published_at')
                    and event.get('published_date_provenance') ==
                        former.get('published_date_provenance')
                    and event.get('version') == former.get('version')):
                continue
            generic_date_identity = (
                event.get("identity_basis")
                == "date_scoped_generic_heading_review_only"
            )
            kind = (
                ('version_first_seen_date_unknown' if former is None
                 else 'version_notes_edited_date_unknown')
                if version_only
                else "release_date_scoped_identity_review"
                if generic_date_identity and former is None
                else ('release_event_first_seen' if former is None
                      else 'release_event_edited')
            )
            changes.append({
                'source_id': source_id,
                'provider': curr.get('provider', ''),
                'category': 'changelog',
                'change_type': kind,
                'comparison_confidence': confidence,
                'event_id': event['event_id'],
                'release_identity_basis': event.get('identity_basis', 'unrecorded'),
                'title': event.get('title', ''),
                'version': event.get('version'),
                'published_at_candidate': event.get('published_at'),
                'date_evidence_text': event.get('date_evidence_text', ''),
                'date_evidence_provenance': event.get('published_date_provenance', 'none'),
                'section_id': '',
                'heading': event.get('title', ''),
                'date_candidate': event.get('published_at') or '',
                'section_url': event.get('permalink') or curr.get('source_url', ''),
                'evidence_excerpt': event.get('excerpt', '')[:450],
                'evidence_excerpt_truncated': bool(event.get('excerpt_truncated')),
                'importance_hint': 'review_first' if IMPORTANT_TERMS.search(
                    event.get('title', '') + ' ' + event.get('excerpt', '')[:450]
                ) else 'normal',
                'review_status': 'pending_human_verification',
                'approved_for_advisor': False,
                'interpretation_warning': (
                    ('Version first observed on official Markdown; '
                     'publication date unknown; human review required')
                    if version_only and former is None else
                    ('Existing official Markdown version notes edited; '
                     'publication date unknown; human review required')
                    if version_only else
                    ('Generic repeated heading is date-scoped: this might be '
                     'a publisher date correction, not a newly published event; '
                     'manual source matching is required')
                    if kind == "release_date_scoped_identity_review" else
                    'First observed by AgentFuse, NOT necessarily first published today'
                    if former is None else 'Vendor event content changed; review before conclusions'
                ),
            })
    return changes

def _pricing_rate_diffs(current, previous):
    """Compare only fully scoped same-identity rate observations.

    A vendor's first observed price is NOT necessarily an effective-today
    price. Missing a price from one page is NOT a price removal or free tier.
    """
    candidates = []
    for source_id, curr in sorted(current.items()):
        old = previous.get(source_id)
        if not old or curr.get("category") != "pricing":
            continue
        if (curr.get("pricing_evidence_schema") != "1.0"
                or old.get("pricing_evidence_schema") != "1.0"
                or not _usable(curr) or not _usable(old)
                or not _compatible_source(curr, old)):
            continue
        confidence = _confidence(curr, old)

        def comparable_map(row):
            found = {}
            for x in row.get("pricing_observations", []):
                if not x.get("comparable_candidate"):
                    continue
                if not x.get("normalized_amount_decimal") or not x.get("observation_id"):
                    return None
                key = x["observation_id"]
                if key in found:
                    return None  # Ambiguous repeated identity; fail closed.
                found[key] = x
            return found

        before = comparable_map(old)
        after = comparable_map(curr)
        if before is None or after is None:
            continue
        for key, observation in sorted(after.items()):
            earlier = before.get(key)
            if earlier and (
                observation["normalized_amount_decimal"] ==
                    earlier.get("normalized_amount_decimal")
                and observation.get("source_evidence_sha256") ==
                    earlier.get("source_evidence_sha256")
            ):
                continue
            if earlier and (
                observation["normalized_amount_decimal"] ==
                    earlier.get("normalized_amount_decimal")
            ):
                # Text or footnote changed without an actual comparable rate
                # change; keep it in the unclassified page review, not alert
                # a false price increase/decrease.
                continue
            kind = ("rate_first_observed_candidate" if earlier is None
                    else "rate_value_changed_candidate")
            candidates.append({
                "source_id": source_id,
                "provider": curr.get("provider", ""),
                "category": "pricing",
                "change_type": kind,
                "comparison_confidence": confidence,
                "observation_id": key,
                "model_or_service": observation.get("model_or_service"),
                "price_dimension": observation.get("price_dimension"),
                "billing_unit": observation.get("billing_unit"),
                "currency": observation.get("currency"),
                "region": observation.get("region"),
                "tier_or_plan": observation.get("tier_or_plan"),
                "service_mode": observation.get("service_mode"),
                "previous_amount_decimal": (
                    earlier.get("normalized_amount_decimal") if earlier else None
                ),
                "current_amount_decimal": observation.get("normalized_amount_decimal"),
                "raw_displayed_price": observation.get("raw_displayed_price"),
                "table_id": observation.get("table_id"),
                "row_index": observation.get("row_index"),
                "column_index": observation.get("column_index"),
                "section_id": "",
                "heading": observation.get("model_or_service", ""),
                "date_candidate": "",
                "section_url": curr.get("source_url", ""),
                "importance_hint": "review_first",
                "review_status": "pending_human_verification",
                "approved_for_advisor": False,
                "evidence_excerpt": observation.get("raw_displayed_price", "")[:280],
                "interpretation_warning": (
                    "Observed official pricing snapshot difference; no "
                    "vendor effective date or advisor approval is inferred."
                ),
            })
    return candidates


def _price_lines(text):
    """Visible lines that show an amount, each with the label line above it."""
    found = Counter()
    label = ''
    for raw in text.split('\n'):
        line = ' '.join(raw.split())
        if not line:
            continue
        if PRICE_MARKER.search(line):
            found[(label[-80:], line[:160])] += 1
        else:
            label = line
    return found


AMOUNT = re.compile(r'[$€£¥]\s*[\d,]+(?:\.\d+)?')


def _amounts(lines):
    found = Counter()
    for (_, line), count in lines.items():
        for amount in AMOUNT.findall(line):
            found[amount.replace(' ', '')] += count
    return found


def _displayed_price_diffs(current, previous):
    """Price text that changed on the page, independent of any typed parser.

    Catches changes the rate parser cannot type yet, or whose baseline was
    reset by a parser revision. Reordered rows do not count as changes.
    """
    changes = []
    for source_id, curr in sorted(current.items()):
        old = previous.get(source_id)
        if (curr.get('category') != 'pricing' or not _usable(curr) or not _usable(old)
                or not _same_page(curr, old)
                or curr.get('content_sha256') == old.get('content_sha256')):
            continue
        texts = [curr.get('text') or '', old.get('text') or '']
        clipped = any(x.get('text_truncated') for x in (curr, old))
        new_lines, old_lines = map(_price_lines, texts)
        # Near the cut, a line may only have shifted in or out of the text.
        heads = [t[:int(len(t) * 0.85)].rsplit('\n', 1)[0] if clipped else t for t in texts]
        added = _price_lines(heads[0]) - old_lines
        removed = _price_lines(heads[1]) - new_lines
        if _amounts(added) == _amounts(removed):
            continue  # Only wording moved ("Pro" -> "ProPOPULAR"): a page edit.

        def show(lines):
            return [{'label': label, 'line': line} for label, line in list(lines)[:40]]
        changes.append({
            'source_id': source_id,
            'provider': curr.get('provider', ''),
            'category': 'pricing',
            'change_type': 'displayed_price_changed',
            'comparison_confidence': 'partial' if clipped else _confidence(curr, old),
            'section_id': '',
            'heading': curr.get('title', ''),
            'date_candidate': '',
            'section_url': curr.get('source_url', ''),
            'importance_hint': 'review_first',
            'review_status': 'pending_human_verification',
            'approved_for_advisor': False,
            'price_lines_added': show(added),
            'price_lines_removed': show(removed),
            'evidence_excerpt': ' | '.join(line for _, line in list(added)[:6])[:450],
            'interpretation_warning': (
                'Displayed price text differs between two crawls. It may be a '
                'promotion, a billing toggle or a regional page, not a new rate.'
            ),
        })
    return changes


def _typed_diff_covers(record, prior):
    """Typed comparison ran on real evidence, so its silence means no change."""
    if not _compatible_source(record, prior):
        return False
    if record.get('category') == 'changelog':
        return bool(
            record.get('release_events_schema') in {'1.0', '1.1'}
            and record.get('release_events') and prior.get('release_events')
            and not record.get('release_github_ui_error_placeholder_count')
            and not prior.get('release_github_ui_error_placeholder_count')
        )
    return False


def _section_diffs(current, previous):
    """Compare sections only when both complete captures exist.

    Truncated sections/text can suggest removals that never happened: suppress.
    Historical sections on the first crawl are never called fresh news.
    """
    changes = []
    for source_id, curr in sorted(current.items()):
        old = previous.get(source_id)
        if curr.get('category') == 'changelog' and (
            curr.get('release_events_schema') in {'1.0', '1.1'}
            or (old and old.get('release_events_schema') in {'1.0', '1.1'})
        ):
            # Never duplicate or contradict typed release comparisons with
            # coarse h2/h3 section changes or a parser schema migration.
            continue
        if curr.get('category') == 'pricing' and (
            curr.get('pricing_evidence_schema') == '1.0'
            or (old and old.get('pricing_evidence_schema') == '1.0')
        ):
            # Structural price observations supersede generic headings.
            continue
        if not _usable(curr) or not _usable(old):
            continue
        if not _compatible_source(curr, old):
            continue
        confidence = _confidence(curr, old)
        complete = not any(x.get('sections_truncated') for x in (curr, old))
        old_sections = {s['section_id']: s for s in old.get('sections', [])}
        new_sections = {s['section_id']: s for s in curr.get('sections', [])}
        if not old_sections or not new_sections:
            continue
        for key, section in sorted(new_sections.items()):
            was = old_sections.get(key)
            if was is None:
                if not complete:
                    continue  # A truncated list may just have shifted.
                kind = 'section_added'
            elif section.get('sha256') != was.get('sha256'):
                kind = 'section_modified'
            else:
                continue
            changes.append(_section_record(curr, section, kind, confidence))
        if complete:
            for key, section in sorted(old_sections.items()):
                if key not in new_sections:
                    changes.append(_section_record(curr, section, 'section_removed', confidence))
    return changes


def _section_record(record, section, kind, confidence="full"):
    words = section.get('heading', '') + ' ' + section.get('excerpt', '')[:800]
    return {
        'source_id': record['source_id'],
        'provider': record.get('provider', ''),
        'category': record.get('category', ''),
        'change_type': kind,
        'comparison_confidence': confidence,
        'section_id': section['section_id'],
        'heading': section.get('heading', ''),
        'date_candidate': section.get('date_candidate', ''),
        'section_url': section.get('section_url') or record.get('source_url', ''),
        'importance_hint': 'review_first' if IMPORTANT_TERMS.search(words) else 'normal',
        'review_status': 'pending_human_verification',
        'evidence_excerpt': section.get('excerpt', '')[:450],
        'approved_for_advisor': False,
    }


def review_queue(current, previous, changes):
    """Non-authoritative candidate queue. Never an approved recommendations feed."""
    release_changes = _release_diffs(current, previous)
    pricing_changes = _pricing_rate_diffs(current, previous)
    section_changes = _section_diffs(current, previous)
    displayed_prices = _displayed_price_diffs(current, previous)
    queue = (list(release_changes) + list(pricing_changes) + displayed_prices
             + list(section_changes))
    detailed_sources = {x['source_id'] for x in queue}
    # Only generate page-level tasks if no section-level diff is available.
    for item in changes:
        if (item['change_type'] != 'page_text_changed'
                or item['source_id'] in detailed_sources):
            continue
        record = current[item['source_id']]
        prior = previous.get(item['source_id'])
        if _typed_diff_covers(record, prior):
            continue
        # Typed pricing can change text without a comparable numeric price
        # change. This must be reviewed as a page edit, not a rate alert.
        queue.append({
            'source_id': record['source_id'],
            'provider': record.get('provider', ''),
            'category': record.get('category', ''),
            'change_type': 'page_changed_unclassified',
            'section_id': '',
            'heading': record.get('title', ''),
            'date_candidate': '',
            'section_url': record.get('source_url', ''),
            'importance_hint': 'normal',
            'review_status': 'pending_human_verification',
            'evidence_excerpt': (record.get('text') or '')[:450],
            'approved_for_advisor': False,
        })
    return queue


def write_csv(path, rows, fields):
    with open(path, 'w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def export(current, previous, out_dir, category='auto', cohort='auto', source_ids=None, limit=None, offset=0):
    if category not in {'auto', 'all', 'documentation', 'pricing', 'changelog'}:
        raise ValueError('Invalid category filter')
    categories = ({x.get('category') for x in current.values()}
                  if category == 'auto' else
                  {category} if category != 'all' else {'documentation', 'pricing', 'changelog'})
    categories = categories.intersection({'documentation', 'pricing', 'changelog'})
    if not categories:
        raise ValueError('No recognized categories in current exports; pass --category')
    catalog = load_sources()
    known = {s['id']: s for s in catalog}
    if cohort not in {'auto'} | COHORTS:
        raise ValueError('Invalid cohort')
    declared_cohort = _declared_run_cohort(current)
    proven = load_proven_source_ids()
    explicit_scope = cohort != 'auto' or source_ids is not None or limit is not None or offset
    if not explicit_scope:
        manifest = _job_scope(current, categories, declared_cohort)
        if manifest is not None:
            cohort = declared_cohort
        else:
            # Batched or legacy jobs: their own Items define the scope.
            cohort = declared_cohort or 'export_contents'
            manifest = [s for s in catalog if s['id'] in current and s['category'] in categories]
    else:
        if cohort == 'auto':
            cohort = declared_cohort or 'all'
        combined = any(r.get('spider_name') == 'official_sources' for r in current.values())
        manifest = []
        for selection_category in ([None] if combined else sorted(categories)):
            manifest += [s for s in select_sources(selection_category, cohort, source_ids, limit, offset)
                         if s['category'] in categories]
    if not manifest:
        raise ValueError('Expected source selection is empty')
    ids = {s['id'] for s in manifest}
    provenance_validation = _run_provenance(current, catalog)
    # Versioned records carry a fixed source identity. Reject files that
    # attempt to reattribute an official URL to a different provider/category.
    for source_id, row in current.items():
        expected = known.get(source_id)
        if row.get('schema_version') in ('2.1', '2.2') and expected and (
            row.get('provider') != expected['provider']
            or row.get('category') != expected['category']
            or row.get('source_url') != expected['url']
        ):
            raise ValueError('Export has a mismatched source identity')
    unknown = set(current) - {s['id'] for s in load_sources()}
    if unknown:
        raise ValueError(f'Unknown source IDs not in trusted manifest: {sorted(unknown)}')
    current = {k: v for k, v in current.items() if k in ids}
    previous = {k: v for k, v in previous.items() if k in ids}
    for s in manifest:
        if s['id'] not in current:
            current[s['id']] = {
                'source_id': s['id'], 'provider': s['provider'],
                'category': s['category'], 'source_url': s['url'],
                'source_cohort': 'proven' if s['id'] in proven else 'candidate',
                'status': 'not_in_export',
                'error': 'Missing record; job may not have run or robots may have denied access',
                'review_status': 'unverified',
            }
    changes = compare(current, previous)
    queue = review_queue(current, previous, changes)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(out_dir / 'status.csv', [current[k] for k in sorted(current)], STATUS_FIELDS)
    write_csv(out_dir / 'changes.csv', changes, CHANGE_FIELDS)
    write_csv(out_dir / 'section_changes.csv', queue, SECTION_FIELDS)
    with open(out_dir / 'snapshots.jsonl', 'w', encoding='utf-8') as f:
        for k in sorted(current):
            f.write(json.dumps(current[k], ensure_ascii=False) + '\n')
    with open(out_dir / 'review_queue.jsonl', 'w', encoding='utf-8') as f:
        for entry in queue:
            f.write(json.dumps(entry, ensure_ascii=False) + '\n')
    with open(out_dir / 'release_events.jsonl', 'w', encoding='utf-8') as f:
        for row in current.values():
            if row.get('category') == 'changelog':
                for event in row.get('release_events', []):
                    f.write(json.dumps({
                        **event, 'archive_source_id': row['source_id'],
                        'official_source_url': row.get('source_url', ''),
                        'observation_fetched_at_utc': row.get('fetched_at_utc', ''),
                        'approved_for_advisor': False,
                        'review_status': 'unverified',
                    }, ensure_ascii=False) + '\n')
    with open(out_dir / 'pricing_observations.jsonl', 'w', encoding='utf-8') as f:
        for row in current.values():
            for observation in row.get('pricing_observations', []):
                f.write(json.dumps(observation, ensure_ascii=False) + '\n')
    with open(out_dir / 'pricing_rate_changes.jsonl', 'w', encoding='utf-8') as f:
        for entry in queue:
            if entry.get('change_type') in {
                'rate_first_observed_candidate', 'rate_value_changed_candidate',
                'displayed_price_changed',
            }:
                f.write(json.dumps(entry, ensure_ascii=False) + '\n')
    statuses = Counter(x.get('status', 'unknown') for x in current.values())
    summary = {
        'generated_at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'categories': sorted(categories),
        'cohort_scope': cohort,
        'cohort_source': 'requested_job' if declared_cohort is not None else 'legacy_inference_or_explicit',
        'run_provenance_validation': provenance_validation,
        'manifest_sha256': manifest_sha256(catalog),
        'source_ids_explicit': source_ids is not None,
        'limit': limit,
        'offset': offset,
        'sources_expected': len(manifest),
        'sources_captured': statuses['captured'],
        'sources_comparable': sum(bool(_healthy(row)) for row in current.values()),
        'legacy_truncated_captures': sum(row.get('status') == 'captured' and bool(row.get('text_truncated')) for row in current.values()),
        'capture_rate': round(statuses['captured'] / len(manifest), 4) if manifest else 0,
        'statuses': dict(sorted(statuses.items())),
        'outcomes': {
            key: sum(bool(row.get(key)) for row in current.values())
            for key in ('fetch_ok', 'content_complete', 'facts_publishable')
        },
        'change_counts': dict(sorted(Counter(c['change_type'] for c in changes).items())),
        'review_candidates': len(queue),
        'approved_for_advisor': 0,
        'pricing_observation_count': sum(
            len(row.get('pricing_observations', []))
            for row in current.values()
        ),
        'pricing_inventory_incomplete_sources': sum(
            row.get('pricing_evidence_schema') == '1.0'
            and not row.get('pricing_inventory_complete')
            for row in current.values()
        ),
        'pricing_comparable_candidate_count': sum(
            sum(bool(x.get('comparable_candidate')) for x in
                row.get('pricing_observations', []))
            for row in current.values()
        ),
        'warning': 'All evidence and ranking hints are unverified; baselines are never new announcements.',
    }
    (out_dir / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    (out_dir / 'run_quality.json').write_text(
        json.dumps(summary, indent=2) + '\n', encoding='utf-8'
    )
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--current', nargs='+', required=True, type=Path)
    parser.add_argument('--previous', nargs='*', default=[], type=Path)
    parser.add_argument('--category', choices=['auto', 'all', 'documentation', 'pricing', 'changelog'], default='auto')
    parser.add_argument('--cohort', choices=['auto', *sorted(COHORTS)], default='auto')
    parser.add_argument('--source-ids', help='Comma-separated manifest IDs for a bounded Zyte job')
    parser.add_argument('--limit', type=int, help='Same limit used in the Zyte job')
    parser.add_argument('--offset', type=int, default=0, help='Same offset used in the Zyte job')
    parser.add_argument('--out-dir', required=True, type=Path)
    args = parser.parse_args()
    summary = export(read_jsonl(args.current), read_jsonl(args.previous), args.out_dir, args.category, args.cohort, args.source_ids, args.limit, args.offset)
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
