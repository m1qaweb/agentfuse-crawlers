"""The review feed holds only clean, sourced, unapproved facts. Synthetic Items."""

import json
from copy import deepcopy

import pytest

from agentfuse_crawlers.sources import select_sources
from scripts.compare_exports import compare, review_queue
from scripts.export_review_feed import FeedError, build_feed

LONG = "word " * 60


def job(number=5, **edits):
    """A complete priority job; edits replace fields of single Items."""
    rows = {}
    for source in select_sources(None, "priority"):
        rows[source["id"]] = {
            "source_id": source["id"], "provider": source["provider"],
            "category": source["category"], "source_url": source["url"],
            "final_url": source["url"], "schema_version": "2.2", "source_format": "html",
            "zyte_job_id": f"1/4/{number}", "run_started_at_utc": f"2026-11-30T1{number}:00:00+00:00",
            "deployment_revision": "a" * 64, "manifest_sha256": "b" * 64,
            "fetched_at_utc": "2026-11-30T17:51:13+00:00", "status": "needs_review",
            "http_status": 200, "word_count": 300, "error": "", "title": "Title",
            "description": "About this product", "text": LONG, "content_sha256": "c",
            "approved_for_advisor": False, "pricing_evidence_schema": "1.0",
            "release_events_schema": "1.1", "release_events": [], "pricing_observations": [],
        }
        rows[source["id"]].update(edits.get(source["id"], {}))
    return rows


def event(eid="e1", **extra):
    return {"event_id": eid, "title": "New model", "published_at": "2026-11-20",
            "date_evidence_text": "November 20, 2026", "excerpt": "Now generally available.",
            "permalink": "https://developers.openai.com/api/docs/changelog#x",
            "body_sha256": "d" * 64, **extra}


def price(**extra):
    return {"observation_id": "p1", "model_or_service": "model-a", "price_dimension": "input",
            "normalized_amount_decimal": "4.00", "currency": "USD",
            "currency_attribution": "dollar_sign_assumed_usd", "billing_unit": "per_1m_tokens",
            "service_mode": "batch", "region_applicability": "assumed_global",
            "tier_applicability": "assumed_standard", "raw_displayed_price": "$4.00",
            "heading_context": "Batch", "column_label": "Input",
            "comparable_candidate": True, **extra}


def test_nothing_in_the_feed_is_approved():
    feed = build_feed(job())
    assert feed["schemaVersion"] == "agentfuse-review-feed-v1"
    assert feed["reviewState"] == "PENDING_REVIEW"
    assert feed["publicationApproved"] is False
    assert feed["job"]["jobId"] == "1/4/5"
    assert feed["counts"]["sources"] == 100


def test_price_keeps_its_mode_source_and_assumptions():
    feed = build_feed(job(openai_api_pricing={
        "pricing_comparable_candidate_count": 1,
        "pricing_observations": [price(), price(observation_id="p2", comparable_candidate=False)],
    }))
    assert feed["counts"]["prices"] == 1
    row = feed["prices"][0]
    assert (row["amount"], row["unit"], row["serviceMode"]) == ("4.00", "per_1m_tokens", "batch")
    assert row["regionBasis"] == "assumed_global"
    assert row["currencyBasis"] == "dollar_sign_assumed_usd"
    assert row["quote"] == "$4.00"
    assert row["sourceUrl"].startswith("https://developers.openai.com/")
    assert row["checkedAt"] == "2026-11-30T17:51:13+00:00"


def test_changelog_keeps_recent_dated_entries_with_short_excerpts():
    feed = build_feed(job(openai_api_changelog={"release_events": [
        event(), event("old", published_at="2026-01-01"), event("undated", published_at=None),
        event("long", excerpt="detail " * 200),
    ]}))
    assert {e["id"] for e in feed["changelog"]} == {"e1", "long"}
    assert all(len(e["excerpt"]) <= 281 for e in feed["changelog"])
    assert feed["changelog"][0]["dateEvidence"] == "November 20, 2026"
    assert LONG.strip() not in json.dumps(feed)


def test_version_only_entries_ask_for_a_summary():
    feed = build_feed(job(openai_api_changelog={"release_events": [
        event(title="v2.36.0", excerpt="")]}))
    assert feed["changelog"][0]["needsSummary"] is True


def test_github_badge_heading_is_replaced_by_the_real_title():
    feed = build_feed(job(github_copilot_changelog={"release_events": [
        event(title="Nov.18 Improvement", excerpt="Customize GitHub Copilot for your team copilot"),
        event("empty", title="Nov.18 Release", excerpt=""),
    ]}))
    assert [e["title"] for e in feed["changelog"]] == [
        "Customize GitHub Copilot for your team"]


def test_short_untitled_entry_keeps_its_first_line():
    feed = build_feed(job(openai_api_changelog={"release_events": [event(
        title="Updated topic: Watermarking", title_provenance="body_excerpt",
        excerpt="Updated topic: Watermarking Added two models.")]}))
    assert feed["changelog"][0]["title"] == "Updated topic: Watermarking"
    assert feed["changelog"][0]["titleIsExcerpt"] is True


def test_undecided_publisher_terms_are_marked_on_every_fact():
    feed = build_feed(job(cursor_changelog={"release_events": [event()]}))
    assert feed["changelog"][0]["termsReview"] == "owner_decision_pending"
    by_id = {s["sourceId"]: s for s in feed["sources"]}
    assert by_id["cursor_docs"]["termsReview"] == "owner_decision_pending"
    assert by_id["openai_api_docs"]["termsReview"] == "none"


def test_moved_and_failed_sources_are_reported_not_hidden():
    feed = build_feed(job(
        xai_docs={"status": "rejected_redirect",
                  "redirect_review_target": "https://docs.grok.com/overview"},
        kiro_docs={"status": "http_error", "http_status": 500, "error": "HTTP 500"}))
    found = {p["sourceId"]: (p["kind"], p["detail"]) for p in feed["problems"]}
    assert found["xai_docs"] == ("moved_off_site", "https://docs.grok.com/overview")
    assert found["kiro_docs"] == ("unavailable", "HTTP 500")
    assert "xai_docs" not in {d["sourceId"] for d in feed["docs"]}


def test_incomplete_mixed_or_relabelled_jobs_are_refused():
    missing = job()
    del missing["openai_api_docs"]
    with pytest.raises(FeedError, match="no Item"):
        build_feed(missing)
    mixed = job()
    mixed["openai_api_docs"]["zyte_job_id"] = "1/4/6"
    with pytest.raises(FeedError, match="more than one job"):
        build_feed(mixed)
    relabelled = job(openai_api_docs={"provider": "Someone else"})
    with pytest.raises(FeedError, match="manifest"):
        build_feed(relabelled)


def test_a_collapsed_crawl_is_refused_unless_allowed():
    previous, current = job(4), job(5)
    for sid in list(current)[:20]:
        current[sid].update(status="http_error", http_status=403)
    with pytest.raises(FeedError, match="fell from 100 to 80"):
        build_feed(current, previous)
    assert build_feed(current, previous, allow_degraded=True)["counts"]["problems"] == 20


def test_price_change_that_alternates_is_marked():
    def prices(number, text):
        return job(number, devin_pricing={"text": text, "content_sha256": text})
    low, high = "Pro\n$20/mo", "Pro\n$25/mo"
    first = build_feed(prices(5, high), prices(4, low))
    change = next(c for c in first["changes"] if c["sourceId"] == "devin_pricing")
    assert change["kind"] == "displayed_price_changed"
    assert change["alternatesWithOlderCrawl"] is False
    again = build_feed(prices(5, high), prices(4, low), [prices(3, high)])
    change = next(c for c in again["changes"] if c["sourceId"] == "devin_pricing")
    assert change["alternatesWithOlderCrawl"] is True


def test_reworded_plan_label_is_a_page_edit_not_a_price_change():
    def item(text):
        return job(5, devin_pricing={"text": text, "content_sha256": text})
    new = item("ProPOPULAR\n$20per month\nCompare\nPro$20/month")
    old = item("Pro\n$20per month\nCompare\nPro$20/monthGet Pro")
    kinds = {x["change_type"] for x in review_queue(new, old, compare(new, old))}
    assert kinds == {"page_changed_unclassified"}


def test_release_under_a_new_id_is_not_a_new_release():
    def item(*events):
        return job(5, openai_api_changelog={
            "release_events": list(events), "content_sha256": str(len(events)),
            "release_identity_revision": "v9"})
    old, new = item(event("a")), item(event("b"), event("c", title="Other", body_sha256="f"))
    queue = review_queue(new, old, compare(new, old))
    assert [(x["change_type"], x["event_id"]) for x in queue] == [
        ("release_event_first_seen", "c")]


def test_entries_with_random_github_anchors_are_left_out():
    feed = build_feed(job(openai_api_changelog={"release_events": [
        event("bad", permalink="https://github.com/qdrant/qdrant/releases#hd-7e673bee"),
        event("good", permalink="https://github.com/qdrant/qdrant/releases/tag/v1"),
    ]}))
    assert [e["id"] for e in feed["changelog"]] == ["good"]


def test_same_inputs_give_the_same_feed():
    current = job(openai_api_changelog={"release_events": [event(), event("e2")]})
    shuffled = dict(reversed(list(deepcopy(current).items())))
    assert json.dumps(build_feed(current)) == json.dumps(build_feed(shuffled))


def test_repeated_fact_ids_are_refused():
    same = {"pricing_comparable_candidate_count": 2,
            "pricing_observations": [price(), price()]}
    with pytest.raises(FeedError, match="Repeated ids in prices"):
        build_feed(job(openai_api_pricing=same))
