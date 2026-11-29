from types import SimpleNamespace

import pytest
from scrapy import Request
from scrapy.exceptions import IgnoreRequest
from scrapy.http import TextResponse
from scrapy.robotstxt import ProtegoRobotParser
from scrapy.utils.test import get_crawler
from twisted.internet.defer import Deferred

from agentfuse_crawlers.robots import DENIED_REASON_META, PoliteRobotsTxtMiddleware

UA = "AgentFuseResearchBot/0.2"


def middleware():
    crawler = get_crawler(settings_dict={"ROBOTSTXT_OBEY": True, "USER_AGENT": UA})
    crawler.stats.open_spider()
    crawler.engine = SimpleNamespace(downloader=SimpleNamespace(per_slot_settings={}, slots={}))
    return PoliteRobotsTxtMiddleware(crawler)


def parser(body):
    return ProtegoRobotParser(body.encode(), None)


def robots_response(status, body=b"User-agent: *\nAllow: /\n"):
    return TextResponse("https://docs.example.com/robots.txt", status=status, body=body)


@pytest.mark.parametrize("status", [429, 500, 503])
def test_unreachable_robots_status_means_disallow_all(status):
    mw = middleware()
    response = mw._fail_closed(robots_response(status), "docs.example.com")
    assert not parser(response.text).allowed("https://docs.example.com/page", UA)
    request = Request("https://docs.example.com/page")
    with pytest.raises(IgnoreRequest):
        mw.process_request_2(parser(response.text), request)
    assert request.meta[DENIED_REASON_META] == "robots_txt_unreachable"


@pytest.mark.parametrize("status", [200, 404])
def test_reachable_or_missing_robots_keeps_publisher_rules(status):
    mw = middleware()
    response = robots_response(status)
    assert mw._fail_closed(response, "docs.example.com") is response


def test_robots_download_error_means_disallow_all():
    mw = middleware()
    mw._parsers["docs.example.com"] = Deferred()
    mw._robots_error(ConnectionError("dns"), "docs.example.com")
    request = Request("https://docs.example.com/page")
    with pytest.raises(IgnoreRequest):
        mw.process_request_2(mw._parsers["docs.example.com"], request)
    assert request.meta[DENIED_REASON_META] == "robots_txt_unreachable"


def test_disallow_rule_is_recorded_as_robots_denial():
    mw = middleware()
    request = Request("https://docs.example.com/private/page")
    with pytest.raises(IgnoreRequest):
        mw.process_request_2(parser("User-agent: *\nDisallow: /private\n"), request)
    assert request.meta[DENIED_REASON_META] == "robots_txt_disallowed"


def test_crawl_delay_is_enforced_on_the_host_slot():
    mw = middleware()
    slot = SimpleNamespace(delay=3.0, randomize_delay=True)
    mw.crawler.engine.downloader.slots["docs.example.com"] = slot
    request = Request("https://docs.example.com/page")
    mw.process_request_2(parser("User-agent: *\nCrawl-delay: 7\nAllow: /\n"), request)
    assert slot.delay == 7.0 and slot.randomize_delay is False
    settings = mw.crawler.engine.downloader.per_slot_settings["docs.example.com"]
    assert settings == {"delay": 7.0, "randomize_delay": False}
    assert request.meta["autothrottle_dont_adjust_delay"] is True


def test_no_crawl_delay_leaves_default_politeness():
    mw = middleware()
    request = Request("https://docs.example.com/page")
    mw.process_request_2(parser("User-agent: *\nAllow: /\n"), request)
    assert mw.crawler.engine.downloader.per_slot_settings == {}
    assert "autothrottle_dont_adjust_delay" not in request.meta
