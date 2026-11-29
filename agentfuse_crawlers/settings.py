BOT_NAME = "agentfuse_crawlers"
SPIDER_MODULES = ["agentfuse_crawlers.spiders"]
NEWSPIDER_MODULE = "agentfuse_crawlers.spiders"

# Respect publisher access controls; do not bypass login, CAPTCHAs, or robots.txt.
ROBOTSTXT_OBEY = True
USER_AGENT = "AgentFuseResearchBot/0.2 (+https://github.com/m1qaweb/agentfuse-crawlers)"
DOWNLOADER_MIDDLEWARES = {
    "scrapy.downloadermiddlewares.robotstxt.RobotsTxtMiddleware": None,
    "agentfuse_crawlers.robots.PoliteRobotsTxtMiddleware": 100,
}

# Politeness: one request at a time per host, >=3s apart, slower under load.
# Global concurrency only spreads work across different hosts.
CONCURRENT_REQUESTS = 8
CONCURRENT_REQUESTS_PER_DOMAIN = 1
DOWNLOAD_DELAY = 3
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 3
AUTOTHROTTLE_MAX_DELAY = 30
AUTOTHROTTLE_TARGET_CONCURRENCY = 1
DOWNLOAD_TIMEOUT = 40
DOWNLOAD_MAXSIZE = 8_000_000
DOWNLOAD_WARNSIZE = 4_000_000
CLOSESPIDER_TIMEOUT = 3 * 60 * 60

# 429 is deliberately not retried: a rate limit is recorded, never pushed past.
RETRY_ENABLED = True
RETRY_TIMES = 2
RETRY_HTTP_CODES = [500, 502, 503, 504, 522, 524, 408]

# Source pages handle their own same-host redirects (see spiders/official.py);
# global redirects stay on so robots.txt redirects resolve normally.
REDIRECT_ENABLED = True
REDIRECT_MAX_TIMES = 3
METAREFRESH_ENABLED = False
COOKIES_ENABLED = False
TELNETCONSOLE_ENABLED = False
LOG_LEVEL = "INFO"
DEFAULT_REQUEST_HEADERS = {
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.8",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

# Every job makes fresh requests; never reuse an earlier crawl's HTML.
HTTPCACHE_ENABLED = False
FEED_EXPORT_ENCODING = "utf-8"
EXTENSIONS = {
    "agentfuse_crawlers.extensions.coverage.SourceCoverageAudit": 100,
}
