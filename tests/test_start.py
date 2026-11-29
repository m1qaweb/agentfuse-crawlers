"""Scrapy 2.18+ async start schedules exactly the selected manifest URLs."""

import asyncio

import pytest
import scrapy

from agentfuse_crawlers.sources import load_priority_source_ids, select_sources
from agentfuse_crawlers.source_lifecycle import collection_decision
from agentfuse_crawlers.spiders.official import (
    AllSourcesSpider, ChangelogSpider, DocumentationSpider, PricingSpider,
)


def _collect(spider):
    async def collect():
        return [output async for output in spider.start()]
    return asyncio.run(collect())


@pytest.mark.parametrize(('klass', 'category'), [
    (ChangelogSpider, 'changelog'),
    (DocumentationSpider, 'documentation'),
    (PricingSpider, 'pricing'),
    (AllSourcesSpider, None),
])
@pytest.mark.parametrize('cohort', ['all', 'proven', 'priority'])
def test_spider_requests_every_crawlable_selected_source(klass, category, cohort):
    spider = klass(cohort=cohort)
    outputs = _collect(spider)
    expected = select_sources(category, cohort=cohort)
    assert len(outputs) == len(expected)
    for output, source in zip(outputs, expected):
        allowed, status = collection_decision(source)
        if allowed:
            assert isinstance(output, scrapy.Request)
            assert output.url == source["url"]
            assert output.cb_kwargs["source"] == source
            assert output.meta["dont_redirect"] is True
            assert not output.meta.get("dont_obey_robotstxt")
        else:
            assert isinstance(output, dict)
            assert output["source_id"] == source["id"]
            assert output["status"] == status
            assert output["http_status"] is None


def test_default_scope_is_the_whole_category():
    spider = ChangelogSpider()
    assert spider.cohort == "all"
    assert spider.selected == select_sources("changelog", "all")
    assert spider.run_context["selection_source_count"] == len(spider.selected)


def test_combined_spider_covers_every_category_in_one_job():
    spider = AllSourcesSpider(cohort="priority")
    assert {s["id"] for s in spider.selected} == load_priority_source_ids()
    assert {s["category"] for s in spider.selected} == {"documentation", "pricing", "changelog"}


def test_priority_cohort_has_100_crawlable_sources():
    selected = select_sources(None, "priority")
    assert len(selected) == 100
    assert all(collection_decision(s)[0] for s in selected)


def test_batches_and_explicit_ids_are_bounded():
    spider = PricingSpider(cohort="candidate", offset="15", limit="15")
    assert spider.selected == select_sources("pricing", "candidate", offset=15, limit=15)
    assert spider.offset == 15
    single = ChangelogSpider(source_ids="cursor_changelog")
    assert [s["id"] for s in single.selected] == ["cursor_changelog"]
    assert [r.url for r in _collect(single)] == ["https://cursor.com/changelog"]


def test_unknown_arguments_from_old_schedules_are_ignored():
    spider = ChangelogSpider(cohort="all", confirm_full_inventory="yes",
                             collection_mode="validation")
    assert len(spider.selected) == len(select_sources("changelog", "all"))


def test_excluded_source_is_held_without_any_request():
    outputs = _collect(DocumentationSpider(source_ids="vast_ai_docs"))
    assert len(outputs) == 1 and isinstance(outputs[0], dict)
    assert outputs[0]["status"] == "source_excluded_by_publisher_terms"
    assert outputs[0]["error"] == "publisher_terms_restrict_automated_access"


def test_fresh_capture_settings_preserve_robots_txt_redirect_handling():
    from scrapy.utils.project import get_project_settings
    settings = get_project_settings()
    assert settings.getbool("ROBOTSTXT_OBEY")
    middlewares = settings.getdict("DOWNLOADER_MIDDLEWARES")
    assert middlewares["agentfuse_crawlers.robots.PoliteRobotsTxtMiddleware"] == 100
    assert middlewares["scrapy.downloadermiddlewares.robotstxt.RobotsTxtMiddleware"] is None
    assert settings.getint("CONCURRENT_REQUESTS_PER_DOMAIN") == 1
    assert settings.getfloat("DOWNLOAD_DELAY") >= 3
    assert 429 not in settings.getlist("RETRY_HTTP_CODES")
    assert not settings.getbool("HTTPCACHE_ENABLED")
    assert settings.getbool("REDIRECT_ENABLED")
    assert not settings.getbool("METAREFRESH_ENABLED")
    assert settings.get("DEFAULT_REQUEST_HEADERS")["Cache-Control"] == "no-cache"
