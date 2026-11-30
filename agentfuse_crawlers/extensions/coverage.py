"""Run accounting: every selected source must produce exactly one summary Item.

Scrapy 'finished' means the crawl lifecycle ended; the agentfuse/coverage/*
stats say how many sources were actually captured.
"""

from collections import Counter

from scrapy import signals
from scrapy.exceptions import CloseSpider

VALID_NAMES = {
    "official_sources", "official_documentation", "official_pricing",
    "official_changelogs",
}


OUTCOMES = ("fetch_ok", "content_complete", "facts_publishable")


def _comparable(item):
    """Conservative page completeness, not approval of any vendor fact."""
    if (item.get("category") == "changelog"
            and item.get("release_events_schema") == "1.1"):
        return bool(
            item.get("status") == "captured"
            and item.get("content_sha256")
            and item.get("release_window_complete")
            and not item.get("release_event_evidence_lost")
            and not item.get("release_event_identity_collision")
            and not item.get("release_recent_body_loss_count", 0)
        )
    if (item.get("category") == "documentation"
            and item.get("documentation_evidence_schema") == "1.0"):
        return bool(
            item.get("status") == "captured"
            and item.get("content_sha256")
            and item.get("documentation_scope_status") == "scoped_page"
            and item.get("documentation_topic_candidates")
            and not item.get("documentation_source_sections_truncated")
            and not item.get("documentation_item_budget_truncated")
        )
    if item.get("category") == "pricing" and item.get("pricing_evidence_schema") == "1.0":
        return bool(
            item.get("status") == "captured"
            and item.get("content_sha256")
            and item.get("pricing_inventory_complete")
            and item.get("pricing_comparable_candidate_count", 0) > 0
            and not item.get("pricing_evidence_lost_to_item_budget")
        )
    return bool(
        item.get("status") == "captured"
        and item.get("content_sha256")
        and not any(item.get(field) for field in (
            "text_truncated", "sections_truncated", "tables_truncated",
        ))
    )


class SourceCoverageAudit:
    def __init__(self, crawler):
        self.crawler = crawler
        self.observed = {}
        self.duplicates = set()
        self.comparable = set()
        self.status_counts = Counter()
        self.category_captured = Counter()
        self.reason_counts = Counter()
        self.outcomes = {}
        self.fact_counts = Counter()

    @classmethod
    def from_crawler(cls, crawler):
        instance = cls(crawler)
        crawler.signals.connect(instance.item_scraped, signal=signals.item_scraped)
        crawler.signals.connect(instance.spider_idle, signal=signals.spider_idle)
        crawler.signals.connect(instance.spider_closed, signal=signals.spider_closed)
        return instance

    def item_scraped(self, item, response, spider):
        if spider.name not in VALID_NAMES or not hasattr(item, "get"):
            return
        source_id = item.get("source_id", "")
        if not source_id:
            return
        if source_id in self.observed:
            self.duplicates.add(source_id)
        status = item.get("status", "unknown")
        self.observed[source_id] = status
        self.status_counts[status] += 1
        if status == "captured":
            self.category_captured[item.get("category", "unknown")] += 1
        self.reason_counts.update(item.get("diagnostic_reason_codes") or ())
        self.outcomes[source_id] = tuple(bool(item.get(k)) for k in OUTCOMES)
        self.fact_counts[item.get("category", "unknown")] += (
            item.get("publishable_fact_count") or 0)
        if _comparable(item):
            self.comparable.add(source_id)

    def summary(self, spider):
        expected = {row["id"] for row in spider.selected}
        observed = set(self.observed)
        missing = expected - observed
        extra = observed - expected
        captured = sum(s == "captured" for sid, s in self.observed.items() if sid in expected)
        partial = sum(s == "partial_capture" for sid, s in self.observed.items() if sid in expected)
        comparable = len(self.comparable & expected)
        if missing or extra or self.duplicates:
            quality = "coverage_incomplete"
        elif captured == 0 and partial == 0:
            quality = "no_usable_sources"
        elif captured != len(expected):
            quality = "partially_captured"
        else:
            quality = "all_captured"

        stats = self.crawler.stats
        metrics = {
            "expected_sources": len(expected),
            "reported_sources": len(expected & observed),
            "captured_sources": captured,
            "partial_sources": partial,
            "comparable_sources": comparable,
            "missing_sources": len(missing),
            "duplicate_sources": len(self.duplicates),
            "unexpected_sources": len(extra),
            "captured_rate": round(captured / len(expected), 4) if expected else 0,
        }
        outcome_totals = [
            sum(flags[i] for sid, flags in self.outcomes.items() if sid in expected)
            for i in range(len(OUTCOMES))
        ]
        metrics.update({f"{k}_sources": v for k, v in zip(OUTCOMES, outcome_totals)})
        for key, value in metrics.items():
            stats.set_value("agentfuse/coverage/" + key, value)
        for key, value in self.status_counts.items():
            stats.set_value("agentfuse/coverage/status/" + str(key), value)
        for key, value in self.category_captured.items():
            stats.set_value("agentfuse/coverage/captured_by_category/" + str(key), value)
        for key, value in self.fact_counts.items():
            stats.set_value("agentfuse/coverage/publishable_facts/" + str(key), value)
        for code, count in self.reason_counts.items():
            stats.set_value("agentfuse/diagnostics/reason/" + code, count)
        stats.set_value("agentfuse/run/quality_outcome", quality)
        for field, value in (getattr(spider, "run_context", None) or {}).items():
            stats.set_value("agentfuse/run/" + field, value)

        if missing:
            spider.logger.warning("Missing %d source Items: %s", len(missing),
                                  ", ".join(sorted(missing)[:15]))
        spider.logger.info(
            "Coverage: %d/%d reported, fetch_ok=%d content_complete=%d "
            "facts_publishable=%d; captured=%d partial=%d comparable=%d (%s)",
            len(expected & observed), len(expected), *outcome_totals,
            captured, partial, comparable, quality,
        )
        return missing, captured, partial

    def spider_idle(self, spider):
        if spider.name not in VALID_NAMES:
            return
        _, captured, partial = self.summary(spider)
        if captured == 0 and partial == 0:
            raise CloseSpider("agentfuse_no_usable_sources")

    def spider_closed(self, spider, reason):
        if spider.name in VALID_NAMES:
            self.summary(spider)
            self.crawler.stats.set_value("agentfuse/coverage/close_reason", reason)
