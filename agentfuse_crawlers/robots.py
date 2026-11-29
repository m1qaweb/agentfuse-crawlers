"""robots.txt compliance on top of Scrapy's standard RobotsTxtMiddleware.

Scrapy treats an unreachable robots.txt (5xx, 429, DNS/connection failure)
as "no rules". Per RFC 9309 section 2.3.1.4 we instead treat it as a full
disallow for this job. A real 4xx (missing file) still means no rules.
Crawl-delay directives for our user agent are enforced per host.
"""
from urllib.parse import urlsplit

from scrapy.downloadermiddlewares.robotstxt import RobotsTxtMiddleware
from scrapy.exceptions import IgnoreRequest
from scrapy.utils.misc import build_from_crawler

DISALLOW_ALL = b"User-agent: *\nDisallow: /\n"
DENIED_REASON_META = "agentfuse_robots_denied_reason"


class PoliteRobotsTxtMiddleware(RobotsTxtMiddleware):

    def __init__(self, crawler):
        super().__init__(crawler)
        self._unreachable = set()

    async def _parse_robots(self, response, netloc, request):
        await super()._parse_robots(self._fail_closed(response, netloc), netloc, request)

    def _fail_closed(self, response, netloc):
        if response.status == 429 or response.status >= 500:
            self._unreachable.add(netloc)
            self._stats.inc_value("agentfuse/robots/unreachable_disallow_all")
            return response.replace(body=DISALLOW_ALL)
        return response

    def _robots_error(self, exc, netloc):
        super()._robots_error(exc, netloc)
        self._unreachable.add(netloc)
        self._stats.inc_value("agentfuse/robots/unreachable_disallow_all")
        self._parsers[netloc] = build_from_crawler(
            self._parserimpl, self.crawler, DISALLOW_ALL,
        )

    def process_request_2(self, rp, request):
        netloc = urlsplit(request.url).netloc
        try:
            super().process_request_2(rp, request)
        except IgnoreRequest:
            request.meta[DENIED_REASON_META] = (
                "robots_txt_unreachable" if netloc in self._unreachable
                else "robots_txt_disallowed"
            )
            raise
        if rp is not None:
            self._apply_crawl_delay(rp, request)

    def _apply_crawl_delay(self, rp, request):
        useragent = self._robotstxt_useragent or request.headers.get(
            b"User-Agent", self._default_useragent,
        )
        try:
            delay = rp.crawl_delay(useragent)
        except (AttributeError, NotImplementedError):
            return
        if not delay:
            return
        downloader = self.crawler.engine.downloader
        host = urlsplit(request.url).hostname or ""
        downloader.per_slot_settings[host] = {
            **downloader.per_slot_settings.get(host, {}),
            "delay": float(delay), "randomize_delay": False,
        }
        slot = downloader.slots.get(host)
        if slot is not None:
            slot.delay = max(slot.delay, float(delay))
            slot.randomize_delay = False
        request.meta["autothrottle_dont_adjust_delay"] = True
        self._stats.max_value("agentfuse/robots/max_crawl_delay", float(delay))
