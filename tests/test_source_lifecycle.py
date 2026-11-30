from agentfuse_crawlers.source_lifecycle import (
    collection_decision, load_lifecycle_registry, source_lifecycle,
    source_lifecycle_summary,
)
from agentfuse_crawlers.sources import load_sources

BY_ID = {s["id"]: s for s in load_sources()}


def test_unlisted_sources_are_active_and_crawled():
    assert collection_decision(BY_ID["openai_api_docs"]) == (True, "active")
    assert source_lifecycle(BY_ID["openai_api_docs"])["state"] == "active"


def test_unresolved_robots_restriction_is_quarantined():
    assert collection_decision(BY_ID["v0_docs"]) == (False, "source_quarantined")


def test_pages_that_give_nothing_are_skipped_but_useful_alternates_are_not():
    for sid in ("make_pricing", "codesandbox_docs", "bubble_pricing", "promptfoo_docs"):
        assert collection_decision(BY_ID[sid]) == (False, "source_quarantined")
    # Render publishes its prices as Markdown, so it stays active.
    assert collection_decision(BY_ID["render_pricing"]) == (True, "active")


def test_publisher_terms_restrictions_are_excluded_with_a_reference():
    for sid in ("vast_ai_docs", "voyage_ai_docs", "braintrust_docs", "letta_pricing"):
        allowed, status = collection_decision(BY_ID[sid])
        assert not allowed and status == "source_excluded_by_publisher_terms"
        assert source_lifecycle(BY_ID[sid])["reference_url"].startswith("https://")


def test_degraded_sources_are_still_crawled():
    assert collection_decision(BY_ID["kiro_docs"]) == (True, "degraded")


def test_registry_urls_match_the_manifest():
    for sid, entry in load_lifecycle_registry()["overrides"].items():
        assert entry["source_url"] == BY_ID[sid]["url"]
    summary = source_lifecycle_summary()
    assert summary["manifest_source_count"] == len(BY_ID)
    assert summary["crawlable"] == len(BY_ID) - 36
