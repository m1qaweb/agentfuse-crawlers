from scrapy.http import TextResponse

from agentfuse_crawlers.markdown_html import (
    is_markdown_response, is_markdown_url, markdown_to_html,
)
from agentfuse_crawlers.sources import load_sources
from agentfuse_crawlers.spiders.official import PricingSpider

MARKDOC = """# Gemini Developer API pricing

## Gemini 4 Carbon  {% id="gemini-4-carbon" %}

{% tabs %}
  {% tab title="Standard" %}
  {% table %}
  * Feature
  * Free Tier
  * Paid Tier, per 1M tokens in USD

  ---

  * Input price
  * Not available
  * $2.00 per 1M tokens

  ---

  * Output price (including thinking tokens)
  * Not available
  * $10.00 per 1M
  tokens
  {% /table %}
  {% /tab %}
{% /tabs %}
"""


def test_only_explicit_md_and_llms_txt_urls_with_markdown_types_are_converted():
    assert is_markdown_url("https://aistudio.google.com/docs/pricing.md")
    assert is_markdown_url("https://docs.convex.dev/llms.txt")
    assert not is_markdown_url("https://aistudio.google.com/docs/pricing")
    assert is_markdown_response("https://x.dev/a.md", "text/markdown; charset=utf-8")
    assert is_markdown_response("https://docs.x.dev/llms.txt", "text/plain; charset=utf-8")
    assert not is_markdown_response("https://x.dev/a.md", "application/json")
    assert not is_markdown_response("https://x.dev/a", "text/markdown")


def test_markdoc_tables_become_html_tables_and_tags_are_dropped():
    page = markdown_to_html(MARKDOC)
    assert "<title>Gemini Developer API pricing</title>" in page
    assert "{%" not in page
    assert "<th>Paid Tier, per 1M tokens in USD</th>" in page
    assert "<td>$10.00 per 1M tokens</td>" in page
    assert "<pre>" not in page


def test_tabs_keep_distinct_rate_identities():
    batch = MARKDOC.replace('title="Standard"', 'title="Batch"').split("{% tabs %}")[1]
    page = markdown_to_html(MARKDOC.replace("{% /tabs %}", "") + batch)
    assert "<h3>Gemini 4 Carbon (Standard)</h3>" in page
    assert "<h3>Gemini 4 Carbon (Batch)</h3>" in page
    source = next(s for s in load_sources() if s["id"] == "gemini_api_pricing")
    item = list(PricingSpider(source_ids=source["id"]).parse_page(
        TextResponse(source["url"], body=page.encode(),
                     headers={"Content-Type": "text/html; charset=utf-8"}), source))[0]
    models = {o["model_or_service"] for o in item["pricing_observations"]}
    assert {"Gemini 4 Carbon (Standard)", "Gemini 4 Carbon (Batch)"} <= models


def test_spider_extracts_pricing_rows_from_markdown_source():
    source = next(s for s in load_sources() if s["id"] == "gemini_api_pricing")
    spider = PricingSpider(source_ids=source["id"])
    response = TextResponse(source["url"], body=MARKDOC.encode(),
                            headers={"Content-Type": "text/markdown; charset=utf-8"})
    item = list(spider.parse_page(response, source))[0]
    assert item["source_format"] == "markdown"
    assert item["http_status"] == 200
    assert item["pricing_observation_count"] >= 2
    assert item["status"] != "unsupported_content_type"
