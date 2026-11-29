"""Read-only official-source spiders: one fresh request per configured source URL.

An HTTP 200 is *not* a guarantee of source completeness, publication freshness,
or truth. Access failures, robots denials and redirects stay visible as Items.
"""

from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit, urlunsplit

import scrapy

from agentfuse_crawlers.extract import extract_evidence
from agentfuse_crawlers.markdown_html import (
    is_markdown_response, is_markdown_url, markdown_to_html,
)
from agentfuse_crawlers.markdown_releases import (
    allowed_markdown_url, parse_markdown_releases,
)
from agentfuse_crawlers.recent_window import compact_changelog_record
from agentfuse_crawlers.pricing_evidence import (
    MAX_SELECTED_TABLES, compact_pricing_record,
)
from agentfuse_crawlers.documentation_scope import compact_documentation_record
from agentfuse_crawlers.provider_profiles import identify_source_product
from agentfuse_crawlers.robots import DENIED_REASON_META
from agentfuse_crawlers.run_context import build_run_context
from agentfuse_crawlers.diagnostics import derive_diagnostics
from agentfuse_crawlers.source_lifecycle import collection_decision, source_lifecycle
from agentfuse_crawlers.quality import (
    HARD_TEXT_LIMIT, assess_capture, response_freshness,
)
from agentfuse_crawlers.sources import load_proven_source_ids, select_sources

PROVEN_IDS = load_proven_source_ids()
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 3
SCHEMA_VERSION = "2.2"
# Pages that are not real content: keep only a short diagnostic sample.
SAMPLE_ONLY_REASONS = frozenset({
    "access_or_login_challenge",
    "javascript_only_shell",
    "documentation_javascript_shell_suspected",
    "insufficient_substantive_text",
    "documentation_insufficient_content",
})


def _visible_url(raw_url):
    """Keep provenance URL host/path, not query tokens or fragments."""
    parts = urlsplit(raw_url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


TWO_LEVEL_SUFFIXES = frozenset({
    "co.uk", "org.uk", "ac.uk", "com.au", "net.au", "co.jp", "co.in",
    "com.br", "com.cn", "co.kr", "com.sg", "co.nz", "com.hk", "com.tw",
})


def _site(host):
    """Registrable-domain approximation: docs.x.ai and x.ai are one site."""
    labels = (host or "").lower().rstrip(".").split(".")
    if len(labels) >= 3 and ".".join(labels[-2:]) in TWO_LEVEL_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _allowed_redirect(raw_url, source):
    """Follow HTTPS redirects only within the source's own site."""
    try:
        parts = urlsplit(raw_url)
        return (parts.scheme == "https" and bool(parts.hostname)
                and not parts.username and not parts.password
                and parts.port in (None, 443)
                and _site(parts.hostname) == _site(urlsplit(source["url"]).hostname))
    except ValueError:
        return False


class OfficialBaseSpider(scrapy.Spider):
    category = None

    def __init__(self, cohort="all", source_ids=None, limit=None, offset=0,
                 pricing_table_offset=None, pricing_table_limit=None, **kwargs):
        super().__init__(**kwargs)
        self.cohort = cohort or "all"
        self.offset = int(offset or 0)
        # Source IDs must exist in the manifest. Never accept URL arguments.
        self.selected = select_sources(
            self.category, self.cohort, source_ids or None, limit or None, self.offset,
        )
        self.run_context = build_run_context(
            self.name, self.cohort, self.selected, explicit_cohort=True,
        )
        raw_offset = "0" if pricing_table_offset is None else str(pricing_table_offset)
        raw_limit = (str(MAX_SELECTED_TABLES) if pricing_table_limit is None
                     else str(pricing_table_limit))
        if not (raw_offset.isdecimal() and raw_limit.isdecimal()):
            raise ValueError("pricing table offset and limit must be integers")
        self.pricing_table_offset = int(raw_offset)
        self.pricing_table_limit = int(raw_limit)
        if (self.pricing_table_offset > 700
                or not 1 <= self.pricing_table_limit <= MAX_SELECTED_TABLES):
            raise ValueError("pricing table window must be offset=0..700, limit=1..64")

    async def start(self):
        """Required for Scrapy 2.18+; called on every scheduled job."""
        self.logger.info(
            "Starting %s: %d sources (cohort=%s, offset=%d, job_id=%s, revision=%s)",
            self.name, len(self.selected), self.cohort, self.offset,
            self.run_context["zyte_job_id"] or "unknown",
            self.run_context["deployment_revision"][:12],
        )
        for source in self.selected:
            allowed, status = collection_decision(source)
            if not allowed:
                record = self._base_record(source)
                record.update(status=status, error=record["source_lifecycle_reason"],
                              http_status=None, final_url="")
                yield self._emit_status(record)
                continue
            yield self._source_request(source, source["url"], [])

    def _source_request(self, source, url, chain):
        headers = ({"Accept": "text/markdown,text/plain;q=0.9,text/html;q=0.8"}
                   if is_markdown_url(source["url"]) else None)
        return scrapy.Request(
            url,
            callback=self.parse_page,
            errback=self.record_failure,
            cb_kwargs={"source": source},
            headers=headers,
            meta={
                "handle_httpstatus_all": True,
                "dont_redirect": True,
                "source_redirect_chain": chain,
            },
            dont_filter=True,
        )

    def _base_record(self, source):
        lifecycle = source_lifecycle(source)
        return {
            **self.run_context,
            "schema_version": SCHEMA_VERSION,
            "source_id": source["id"],
            "provider": source["provider"],
            "category": source["category"],
            "source_url": source["url"],
            "fetched_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source_cohort": "proven" if source["id"] in PROVEN_IDS else "candidate",
            "source_lifecycle_state": lifecycle["state"],
            "source_lifecycle_reason": lifecycle["reason_code"],
            "review_status": "unverified",
            "approved_for_advisor": False,
            "status": "needs_review",
            "error": "",
        }

    def _emit_status(self, record):
        record.update(derive_diagnostics(record))
        if getattr(self, "crawler", None) is not None:
            self.crawler.stats.inc_value(f'agentfuse/status/{record["status"]}')
        return record

    def parse_page(self, response, source):
        record = self._base_record(source)
        meta = response.request.meta if response.request is not None else {}
        chain = list(meta.get("source_redirect_chain", []))
        record.update(
            final_url=_visible_url(response.url),
            http_status=response.status,
            redirect_chain=chain,
            content_type=response.headers.get(b"Content-Type", b"").decode(
                "utf-8", errors="replace")[:200],
            last_modified=response.headers.get(b"Last-Modified", b"").decode(
                "utf-8", errors="replace")[:150],
            etag=response.headers.get(b"ETag", b"").decode(
                "utf-8", errors="replace")[:200],
        )
        record.update(response_freshness(response.headers))

        if response.status in REDIRECT_CODES:
            raw_location = response.headers.get(b"Location", b"").decode(
                "latin-1", errors="replace")
            if not raw_location or len(raw_location) > 2048:
                record.update(status="redirect_needs_review",
                              error="missing_or_long_redirect_location")
                yield self._emit_status(record)
                return
            target = urljoin(response.url, raw_location)
            if not _allowed_redirect(target, source):
                record.update(status="rejected_redirect",
                              error="off_site_or_non_https_redirect",
                              redirect_review_target=_visible_url(target)[:600])
                yield self._emit_status(record)
                return
            seen = chain + [_visible_url(response.url)]
            if len(chain) >= MAX_REDIRECTS or _visible_url(target) in seen:
                record.update(status="redirect_needs_review", error="redirect_limit_or_loop",
                              redirect_review_target=_visible_url(target)[:600])
                yield self._emit_status(record)
                return
            yield self._source_request(source, target, seen)
            return

        if not _allowed_redirect(response.url, source):
            record.update(status="rejected_redirect", error="unexpected_final_host")
            yield self._emit_status(record)
            return
        if response.status == 429:
            record.update(status="source_access_limited", error="HTTP 429")
            yield self._emit_status(record)
            return
        if not 200 <= response.status < 300:
            record.update(status="http_error", error=f"HTTP {response.status}")
            yield self._emit_status(record)
            return
        content_type = response.headers.get(b"Content-Type", b"text/html").decode(
            "latin-1", errors="replace")
        if is_markdown_response(source["url"], content_type):
            page_html = markdown_to_html(response.text)
            record["source_format"] = "markdown"
        elif "html" in content_type.lower():
            page_html = response.text
            record["source_format"] = "html"
        else:
            record.update(status="unsupported_content_type", error="expected_html")
            yield self._emit_status(record)
            return

        try:
            evidence = extract_evidence(
                page_html, source["url"], category=source["category"],
                source_id=source["id"],
                pricing_table_window=(
                    {"table_offset": self.pricing_table_offset,
                     "table_limit": self.pricing_table_limit}
                    if source["category"] == "pricing" else None
                ),
            )
        except Exception as exc:
            self.logger.warning("Failed extracting %s: %s", source["id"], exc)
            record.update(status="extraction_error", error=type(exc).__name__)
            yield self._emit_status(record)
            return

        # The expected product mapping is unverified; a title conflict means
        # the host may be serving the wrong product or a landing page.
        identity = identify_source_product(source, evidence)
        text = evidence.pop("text")
        record.update(evidence)
        record.update(identity)
        record["text_truncated"] = len(text) > HARD_TEXT_LIMIT
        record["source_redirected"] = bool(chain)

        flags = [str(f).lower() for f in response.flags]
        record["scrapy_response_flags"] = flags
        status, reason = assess_capture(
            source["category"], evidence, text,
            cache_warnings=record["freshness_warnings"],
            cached=any("cache" in f for f in flags),
        )
        if identity["source_product_title_conflict"] and status == "captured":
            status, reason = "needs_review", "source_product_title_conflict"
        record.update(status=status, error=reason)
        # Include diagnostics in Item-size compaction, not as hidden overage.
        record.update(derive_diagnostics(record))

        if (source["category"] == "changelog"
                and allowed_markdown_url(source)
                and status != "blocked"
                and (not evidence.get("release_window_complete")
                     or evidence.get("release_event_count", 0) < 2)
                and (len(text) > HARD_TEXT_LIMIT
                     or not evidence.get("release_event_count"))):
            # Only the single allowlisted publisher-host Markdown URL may be
            # used; this is a format alternate, never a robot/captcha bypass.
            primary_record = compact_changelog_record(record, text, keep_text=True)
            primary_record["markdown_alternate_attempted"] = True
            yield scrapy.Request(
                allowed_markdown_url(source),
                callback=self.parse_official_markdown,
                errback=self.markdown_fetch_failed,
                cb_kwargs={"source": source, "primary": primary_record},
                meta={"handle_httpstatus_all": True, "dont_redirect": True},
                dont_filter=True,
                headers={"Accept": "text/markdown,text/plain;q=0.9"},
            )
            return

        if status == "blocked" or reason in SAMPLE_ONLY_REASONS:
            record["text_sample"] = text[:500]
        else:
            record["text"] = text[:HARD_TEXT_LIMIT]
        if source["category"] == "changelog":
            record = compact_changelog_record(record, text, keep_text="text" in record)
        if source["category"] == "pricing":
            try:
                record = compact_pricing_record(record, text)
            except ValueError:
                record = self._budget_failure(
                    source, response, evidence, "pricing_item_budget_exceeded",
                    pricing_evidence_lost_to_item_budget=True,
                )
        if source["category"] == "documentation":
            try:
                record = compact_documentation_record(record, text)
            except ValueError:
                record = self._budget_failure(
                    source, response, evidence, "documentation_item_budget_exceeded",
                    documentation_item_budget_truncated=True,
                )
        yield self._emit_status(record)

    def _budget_failure(self, source, response, evidence, error, **flags):
        record = self._base_record(source)
        record.update(
            status="partial_capture", error=error,
            content_sha256=evidence.get("content_sha256", ""),
            final_url=_visible_url(response.url),
            http_status=response.status, **flags,
        )
        return record

    def parse_official_markdown(self, response, source, primary):
        """Use exact vetted same-domain Markdown only; no generic discovery."""
        alternate = allowed_markdown_url(source)
        if (not alternate or response.url != alternate
                or not _allowed_redirect(response.url, source)):
            primary["markdown_alternate_result"] = "rejected_url"
            yield self._emit_status(primary)
            return
        if response.status != 200:
            primary["markdown_alternate_result"] = "http_error"
            primary["markdown_alternate_http_status"] = response.status
            yield self._emit_status(primary)
            return
        kind = response.headers.get(b"Content-Type", b"").decode(
            "latin-1", errors="replace",
        ).lower()
        if not any(x in kind for x in ("text/markdown", "text/plain", "text/x-markdown")):
            primary["markdown_alternate_result"] = "unsupported_content_type"
            yield self._emit_status(primary)
            return
        try:
            evidence = parse_markdown_releases(
                response.text, source["id"], source["url"], alternate,
            )
        except Exception as exc:
            self.logger.warning("Unable to read official Markdown %s: %s",
                                source["id"], type(exc).__name__)
            primary["markdown_alternate_result"] = type(exc).__name__
            yield self._emit_status(primary)
            return

        if evidence.get("release_event_count", 0) == 0:
            primary["markdown_alternate_result"] = "no_structured_versions"
            yield self._emit_status(primary)
            return

        record = dict(primary)
        record.update(evidence)
        record.update(response_freshness(response.headers))
        record.update(
            markdown_alternate_result="structured_version_evidence",
            final_url=_visible_url(response.url),
            content_type=kind[:200],
            markdown_source_url=alternate,
            markdown_html_source_url=source["url"],
            markdown_alternate_http_status=200,
            html_source_hash=primary.get("content_sha256", ""),
            http_status=200,
            last_modified=response.headers.get(b"Last-Modified", b"").decode(
                "latin-1", errors="replace")[:150],
            etag=response.headers.get(b"ETag", b"").decode(
                "latin-1", errors="replace")[:200],
        )
        content = record.pop("text")
        cached = any("cache" in str(x).lower() for x in response.flags)
        status, reason = assess_capture(
            "changelog", evidence, content,
            cache_warnings=record["freshness_warnings"], cached=cached,
        )
        record.update(status=status, error=reason)
        record = compact_changelog_record(record, content, keep_text=True)
        yield self._emit_status(record)

    def markdown_fetch_failed(self, failure):
        """A denied alternate never erases the original source observation."""
        primary = failure.request.cb_kwargs["primary"]
        primary["markdown_alternate_result"] = failure.type.__name__
        yield self._emit_status(primary)

    def record_failure(self, failure):
        source = failure.request.cb_kwargs["source"]
        record = self._base_record(source)
        name = failure.type.__name__
        robots_reason = failure.request.meta.get(DENIED_REASON_META)
        record.update(
            status="robots_or_policy_denied" if robots_reason else "fetch_error",
            error=robots_reason or name,
            final_url="", http_status=None,
        )
        self.logger.warning("Failed fetching %s: %s", source["id"], failure.value)
        yield self._emit_status(record)


class AllSourcesSpider(OfficialBaseSpider):
    """Every category in one job, so one Items export covers the whole crawl."""
    name = "official_sources"
    category = None


class DocumentationSpider(OfficialBaseSpider):
    name = "official_documentation"
    category = "documentation"


class PricingSpider(OfficialBaseSpider):
    name = "official_pricing"
    category = "pricing"


class ChangelogSpider(OfficialBaseSpider):
    name = "official_changelogs"
    category = "changelog"
