from types import SimpleNamespace

import pytest
from scrapy.exceptions import CloseSpider

from agentfuse_crawlers.extensions.coverage import SourceCoverageAudit


class Stats:
    def __init__(self):
        self.rows = {}

    def set_value(self, name, value):
        self.rows[name] = value


class Logger:
    def info(self, *args):
        pass

    def warning(self, *args):
        pass


def setup(ids=("a", "b", "c")):
    stats = Stats()
    audit = SourceCoverageAudit(SimpleNamespace(stats=stats))
    spider = SimpleNamespace(name="official_sources", selected=[{"id": i} for i in ids],
                             logger=Logger(), run_context={"requested_cohort": "priority"})
    return audit, spider, stats


def item(sid, status="captured", category="documentation"):
    return {"source_id": sid, "status": status, "category": category,
            "content_sha256": "x", "diagnostic_reason_codes": ["r1"]}


def test_blocked_sources_do_not_stop_the_job_and_are_counted():
    audit, spider, stats = setup()
    audit.item_scraped(item("a", "robots_or_policy_denied"), None, spider)
    audit.item_scraped(item("b", "http_error"), None, spider)
    audit.item_scraped(item("c", "captured", "pricing"), None, spider)
    audit.spider_idle(spider)
    assert stats.rows["agentfuse/coverage/reported_sources"] == 3
    assert stats.rows["agentfuse/coverage/captured_sources"] == 1
    assert stats.rows["agentfuse/coverage/captured_by_category/pricing"] == 1
    assert stats.rows["agentfuse/coverage/status/robots_or_policy_denied"] == 1
    assert stats.rows["agentfuse/diagnostics/reason/r1"] == 3
    assert stats.rows["agentfuse/run/quality_outcome"] == "partially_captured"
    assert stats.rows["agentfuse/run/requested_cohort"] == "priority"


def test_missing_and_duplicate_items_are_reported():
    audit, spider, stats = setup()
    audit.item_scraped(item("a"), None, spider)
    audit.item_scraped(item("a"), None, spider)
    audit.summary(spider)
    assert stats.rows["agentfuse/coverage/missing_sources"] == 2
    assert stats.rows["agentfuse/coverage/duplicate_sources"] == 1
    assert stats.rows["agentfuse/run/quality_outcome"] == "coverage_incomplete"


def test_job_with_nothing_usable_closes_with_a_descriptive_reason():
    audit, spider, stats = setup(ids=("a",))
    audit.item_scraped(item("a", "fetch_error"), None, spider)
    with pytest.raises(CloseSpider) as closed:
        audit.spider_idle(spider)
    assert closed.value.reason == "agentfuse_no_usable_sources"
