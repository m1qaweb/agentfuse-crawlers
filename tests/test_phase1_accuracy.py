"""Regressions from Zyte job 883514/4/4 (2026-11-30). Layouts are minimal and invented."""

from datetime import date, datetime, timezone

import pytest

from agentfuse_crawlers.diagnostics import derive_outcome
from agentfuse_crawlers.extract import extract_evidence
from agentfuse_crawlers.quality import assess_capture
from agentfuse_crawlers.rate_units import (
    detect_dimension, detect_service_mode, detect_unit, dimension_from_unit,
)
from agentfuse_crawlers.release_events import (
    _date_is_inside_prose, extract_release_events,
)
from scripts.compare_exports import compare, review_queue
from lxml import html

PRICING_URL = "https://developers.openai.com/api/docs/pricing"


def pricing(body):
    return extract_evidence(
        "<html><body><main><h1>Pricing</h1>" + body + "</main></body></html>",
        PRICING_URL, category="pricing", source_id="openai_api_pricing",
    )


def changelog(body, source_id="railway_changelog", url="https://railway.com/changelog"):
    return extract_evidence(
        "<html><body><main>" + body + "</main></body></html>",
        url, category="changelog", source_id=source_id,
    )


def rows(evidence):
    return {
        (o["model_or_service"], o["price_dimension"], o["service_mode"]):
            o["normalized_amount_decimal"]
        for o in evidence["pricing_observations"] if o["comparable_candidate"]
    }


# --- prices -----------------------------------------------------------------

def table(cells, heading="Model pricing", head=("Model", "Input", "Output")):
    body = "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in cells)
    return (f"<h2>{heading}</h2><table><thead><tr>"
            + "".join(f"<th>{h}</th>" for h in head)
            + f"</tr></thead><tbody>{body}</tbody></table>")


@pytest.mark.parametrize("tag", ["small", "sup"])
def test_unit_in_small_type_is_not_a_footnote(tag):
    found = rows(pricing(table([
        ("Model A", f"$4 <{tag}>/ MTok</{tag}>", f"$20 <{tag}>/ MTok</{tag}>"),
    ])))
    assert found == {("Model A", "input", None): "4", ("Model A", "output", None): "20"}


def test_reference_marks_and_table_footers_still_block():
    marked = pricing(table([("Model A", "$4 / MTok<sup>1</sup>", "$20 / MTok")]))
    assert rows(marked) == {}
    footer = pricing(table([("Model A", "$4 / MTok", "$20 / MTok")]).replace(
        "</tbody>", "</tbody><tfoot><tr><td>Introductory rates end soon</td></tr></tfoot>"))
    assert rows(footer) == {}


def test_row_small_print_blocks_only_its_own_row():
    found = rows(pricing(table([
        ("Model A<br><small>Only for approved trusted access customers</small>",
         "$4 / MTok", "$20 / MTok"),
        ("Model B", "$1 / MTok", "$2 / MTok"),
    ])))
    assert {key[0] for key in found} == {"Model B"}


@pytest.mark.parametrize("text,unit", [
    ("Input(/Mt)", "per_1m_tokens"),
    ("$0.027 per M input tokens", "per_1m_tokens"),
    ("$0.16 / hr", "per_hour"),
    ("$0.05/min", "per_minute"),
    ("$20/mo", "per_month"),
    ("$24.99 /user/mo", "per_user_month"),
    ("$20/mo per user", "per_user_month"),
    ("$0.33/GB/mo", "per_gb_month"),
    ("$0.10 per GB", "per_gb"),
    ("$2.50 /GPU/hr", "per_gpu_hour"),
    ("$0.05/vCPU/hr", "per_vcpu_hour"),
    ("$0.0005 per invocation", "per_invocation"),
    ("$5 / 10k credits", None),
    ("$0.01/GB/hr", None),
    ("$0.0000115 / GB RAM · second", None),
    ("$0.20 / GB · month", "per_gb_month"),
    ("$19 USD per granted seat per month", "per_user_month"),
])
def test_printed_units(text, unit):
    assert detect_unit(text) == unit


@pytest.mark.parametrize("header,dimension", [
    ("Cache Read(/Mt)", "cached_input"), ("Cache hits", "cached_input"),
    ("Short context | Cached", "cached_input"),
    ("5m cache writes", "cache_write_5m"), ("1h cache writes", "cache_write_1h"),
    ("Notes", None),
])
def test_cache_dimensions_stay_distinct(header, dimension):
    assert detect_dimension(header) == dimension


def test_bare_price_column_uses_only_its_printed_denominator():
    assert dimension_from_unit("Pricing", "per_month") == "subscription"
    assert dimension_from_unit("Cost per hour", "per_hour") == "usage"
    assert dimension_from_unit("Price per million tokens", "per_1m_tokens") == "tokens"
    assert dimension_from_unit("Pricing", "per_1m_tokens") is None
    assert dimension_from_unit("Notes", "per_month") is None


def test_fast_mode_price_never_shares_the_standard_identity():
    found = rows(pricing(
        table([("Model A", "$4 / MTok", "$20 / MTok")])
        + table([("Model A", "$8 / MTok", "$40 / MTok")], heading="Fast mode pricing")
    ))
    assert found[("Model A", "input", None)] == "4"
    assert found[("Model A", "input", "fast")] == "8"


def test_service_mode_needs_one_unambiguous_heading():
    assert detect_service_mode("Input", "", "Features > Batch processing") == ("batch", False)
    assert detect_service_mode("Input", "", "Standard and batch pricing") == (None, True)
    assert detect_service_mode("Input", "", "Batch and priority") == (None, True)
    # A product called "Fast" is not a service mode.
    assert detect_service_mode("Kimi Pro Fast", "", "Text models") == (None, False)


def test_conflicting_amounts_for_one_identity_are_all_rejected():
    found = pricing(
        table([("Model A", "$4 / MTok", "$20 / MTok"), ("Model B", "$1 / MTok", "$2 / MTok"),
               ("Model C", "$1 / MTok", "$2 / MTok"), ("Model D", "$1 / MTok", "$2 / MTok"),
               ("Model E", "$1 / MTok", "$2 / MTok")])
        + table([("Model A", "$5 / MTok", "$20 / MTok")]))
    kept = rows(found)
    assert ("Model A", "input", None) not in kept
    assert kept[("Model A", "output", None)] == "20"
    assert found["pricing_conflicting_identity_count"] == 1
    assert found["pricing_page_scope_ambiguous"] is False
    blocked = [o for o in found["pricing_observations"]
               if "conflicting_amounts_for_identity" in o["normalization_blockers"]]
    assert len(blocked) == 2


@pytest.mark.parametrize("cell", ["$30 per index per month", "$0.25 per hour per unit"])
def test_two_denominators_are_not_read_as_one(cell):
    found = pricing(table([("Connector", cell)], head=("Item", "Pricing")))
    assert rows(found) == {}
    assert "compound_billing_unit" in (
        found["pricing_observations"][0]["normalization_blockers"])


def test_regional_cloud_publisher_needs_a_stated_region():
    body = "<html><body><main><h1>Pricing</h1>" + table(
        [("Model A", "$4 / MTok", "$20 / MTok")]) + "</main></body></html>"
    found = extract_evidence(body, "https://aws.amazon.com/bedrock/pricing/",
                             category="pricing", source_id="aws_bedrock_pricing")
    assert found["pricing_comparable_candidate_count"] == 0
    assert {o["region_applicability"] for o in found["pricing_observations"]} == {
        "unstated_regional_publisher"}


def test_region_tabs_without_labels_make_the_whole_page_ambiguous():
    """AWS repeats each model once per region tab with no region in the text."""
    east = [(f"Model {x}", f"${i} / MTok", f"${i * 2} / MTok")
            for i, x in enumerate("ABC", 1)]
    west = [(m, f"${i} / MTok", f"${i * 3} / MTok")
            for i, (m, _, _) in enumerate(east, 11)]
    found = pricing(table(east) + table(west)
                    + table([("Model Z", "$9 / MTok", "$9 / MTok")]))
    assert found["pricing_page_scope_ambiguous"] is True
    assert found["pricing_comparable_candidate_count"] == 0


# --- changelogs -------------------------------------------------------------

def test_date_inside_a_sentence_is_not_the_next_release_date():
    data = changelog("""
      <span>Sep 21</span>
      <h3 id="old">Deprecated Model 3.6</h3>
      <p>This model is deprecated, with a shutdown date of
         <strong>September 14, 2026</strong>. Please migrate to the successor.</p>
      <h3 id="next">Removed Model 2.0</h3><p>It now returns errors for every request.</p>
    """)
    assert all(e["published_at"] != "2026-09-14" for e in data["release_events"])


@pytest.mark.parametrize("markup,inside", [
    ("<p><span>November 20, 2026</span> by the Client team</p>", False),
    ("<div><span>November 20, 2026</span></div>", False),
    ("<p>The endpoint is retired on <b>November 20, 2026</b>, so migrate soon.</p>", True),
    ("<li>Requests change route effective <strong>November 20, 2026</strong> everywhere.</li>",
     True),
])
def test_dateline_versus_date_in_a_sentence(markup, inside):
    node = html.fromstring("<main>" + markup + "</main>").xpath("//span|//b|//strong")[0]
    assert _date_is_inside_prose(node, "November 20, 2026") is inside


def test_future_date_is_rejected_but_the_entry_is_kept():
    main = html.fromstring("<main><h2>December 3, 2026</h2><h3>Routing change</h3>"
                           "<p>Requests move to the new model.</p></main>")
    data = extract_release_events(
        main, "https://railway.com/changelog", "railway_changelog",
        observed_on=date(2026, 11, 30))
    event = data["release_events"][0]
    assert event["published_at"] is None
    assert event["published_date_provenance"] == "rejected_future_date"
    assert event["date_evidence_text"] == "December 3, 2026"
    assert data["release_future_date_rejected_count"] == 1
    # The same page read a week later is simply dated.
    later = extract_release_events(
        main, "https://railway.com/changelog", "railway_changelog",
        observed_on=date(2026, 12, 7))
    assert later["release_events"][0]["published_at"] == "2026-12-03"


@pytest.mark.parametrize("chrome", [
    "Tags", "Subscribe", "Subscribe to our changelog. No spam, guaranteed.",
])
def test_page_furniture_does_not_take_a_release_date(chrome):
    data = changelog(f"""<time datetime="2026-11-25">Nov 25, 2026</time><h4>{chrome}</h4>
      <h2 id="r">CLI available on all plans</h2><p>Everyone can now use it.</p>""")
    assert [(e["title"], e["published_at"]) for e in data["release_events"]] == [
        ("CLI available on all plans", "2026-11-25")]


def test_real_title_that_mentions_subscribing_is_kept():
    data = changelog("""<time datetime="2026-11-25"></time>
      <h2>Subscribe to deployment webhooks</h2><p>Webhooks can be subscribed to.</p>""")
    assert data["release_events"][0]["title"] == "Subscribe to deployment webhooks"


def test_article_h1_is_the_release_title():
    data = changelog("""<article><time datetime="2026-11-06"></time><h1>Realtime voice</h1>
      <p>You can now talk with your agents in a realtime voice call.</p></article>
      <article><time datetime="2026-11-05"></time><h1>Agent apps</h1>
      <p>Build applications that include their own agents.</p></article>""")
    assert [e["title"] for e in data["release_events"]] == ["Realtime voice", "Agent apps"]


GITHUB_RELEASE = """
<section id="release-{v}"><h2 class="sr-only" id="hd-{render}">v{v}</h2>
  <a href="/qdrant/qdrant/releases/tag/v{v}">v{v}</a>
  <div>v{v} maintainer released this <relative-time datetime="{d}T10:00:00Z"></relative-time></div>
  <details><summary>signed</summary><div>This commit was created on GitHub.com and signed with
    GitHub's verified signature.</div></details>
  <div class="markdown-body"><h1>What's Changed</h1><h2>Features</h2>
    <ul><li>Added a better search index for large collections.</li></ul></div>
  <include-fragment><div hidden><h3>Uh oh!</h3></div></include-fragment>
</section>"""


def test_hidden_github_templates_do_not_reject_every_release_page():
    data = changelog(
        GITHUB_RELEASE.format(v="1.20.2", d="2026-11-16", render="1a")
        + GITHUB_RELEASE.format(v="1.20.1", d="2026-11-13", render="2b"),
        source_id="qdrant_changelog", url="https://github.com/qdrant/qdrant/releases")
    assert [(e["title"], e["version"], e["published_at"]) for e in data["release_events"]] == [
        ("v1.20.2", "1.20.2", "2026-11-16"), ("v1.20.1", "1.20.1", "2026-11-13")]
    assert data["release_github_ui_error_placeholder_count"] == 0
    assert "better search index" in data["release_events"][0]["excerpt"]
    assert "signed with" not in data["release_events"][0]["excerpt"]


def test_github_release_identity_survives_random_heading_ids():
    """Job 6 reported 180 unchanged releases as new because ids changed per request."""
    def read(render, url="https://github.com/qdrant/qdrant/releases"):
        return changelog(GITHUB_RELEASE.format(v="1.20.2", d="2026-11-16", render=render),
                         source_id="qdrant_changelog", url=url)["release_events"][0]
    first, second = read("7e673bee"), read("cdc21169")
    assert first["event_id"] == second["event_id"]
    assert first["permalink"] == "https://github.com/qdrant/qdrant/releases/tag/v1.20.2"


def test_github_release_without_a_tag_link_never_uses_the_random_id():
    data = changelog(
        "<section id='release-1'><h2 id='hd-7e673bee'>v1.20.2</h2>"
        "<relative-time datetime='2026-11-16T10:00:00Z'></relative-time>"
        "<div class='markdown-body'><p>Improved the search index.</p></div></section>",
        source_id="qdrant_changelog", url="https://github.com/qdrant/qdrant/releases")
    assert data["release_events"][0]["permalink"].endswith("/releases")
    assert "hd-" not in data["release_events"][0]["permalink"]


def test_changelog_whose_newest_entry_is_years_old_is_not_captured():
    data = changelog("<h2>December 27, 2022</h2><h3>Agentic tooling</h3>"
                     "<p>" + "Navigation text parsed as a release. " * 12 + "</p>")
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    assert assess_capture("changelog", data, data["text"], now=now) == (
        "needs_review", "latest_release_over_one_year_old")


# --- change detection -------------------------------------------------------

def price_item(text, revision, **extra):
    return {
        "source_id": "speechmatics_pricing", "provider": "Speechmatics",
        "category": "pricing", "source_url": "https://www.speechmatics.com/pricing",
        "schema_version": "2.2", "source_format": "html", "status": "needs_review",
        "pricing_evidence_schema": "1.0", "pricing_parser_revision": revision,
        "pricing_observations": [], "title": "Pricing", "text": text,
        "content_sha256": str(hash(text)), **extra,
    }


def queue_for(new, old):
    sid = new["source_id"]
    changes = compare({sid: new}, {sid: old})
    return changes[0], review_queue({sid: new}, {sid: old}, changes)


def test_price_change_is_reported_across_a_parser_upgrade():
    change, queue = queue_for(
        price_item("Batch\nStandard\n$0.16/ hr\nEnhanced\n$0.50/ hr", "v11"),
        price_item("Batch\nStandard\n$0.12/ hr\nEnhanced\n$0.50/ hr", "v10"))
    assert change["change_type"] == "page_text_changed"
    assert change["typed_comparison"] == "baseline_reset_parser_changed"
    assert [x["change_type"] for x in queue] == ["displayed_price_changed"]
    assert queue[0]["price_lines_added"] == [{"label": "Standard", "line": "$0.16/ hr"}]
    assert queue[0]["price_lines_removed"] == [{"label": "Standard", "line": "$0.12/ hr"}]
    assert queue[0]["approved_for_advisor"] is False


def test_reordered_prices_are_not_a_price_change():
    _, queue = queue_for(price_item("A\n$1\nB\n$2", "v11"), price_item("B\n$2\nA\n$1", "v11"))
    assert [x["change_type"] for x in queue] == ["page_changed_unclassified"]


def test_clipped_text_compares_only_the_shared_span():
    long = "A\n$1\n" + "note\n" * 30
    _, queue = queue_for(
        price_item("Banner\n" + long, "v11", text_truncated=True),
        price_item(long + "Z\n$9\n", "v11", text_truncated=True))
    assert all(x["change_type"] != "displayed_price_changed" for x in queue)


def test_different_text_extraction_still_resets_the_page_baseline():
    change, queue = queue_for(
        price_item("A\n$2", "v11", text_extraction_revision="visible_text_v2"),
        price_item("A\n$1", "v11", text_extraction_revision="visible_text_v1"))
    assert change["change_type"] == "new_baseline"
    assert queue == []


def test_unparsed_changelog_edit_is_still_queued_for_review():
    def item(text):
        return {**price_item(text, None), "source_id": "zed_changelog", "category": "changelog",
                "release_events_schema": "1.1", "release_events": []}
    _, queue = queue_for(item("new release text"), item("old release text"))
    assert [x["change_type"] for x in queue] == ["page_changed_unclassified"]


# --- three-part status ------------------------------------------------------

def test_review_status_does_not_hide_a_complete_page_without_facts():
    outcome = derive_outcome({
        "status": "needs_review", "http_status": 200, "category": "pricing",
        "error": "pricing_no_structured_rate_evidence", "word_count": 900,
        "pricing_comparable_candidate_count": 0,
    })
    assert outcome == {"fetch_ok": True, "content_complete": True,
                       "facts_publishable": False, "publishable_fact_count": 0}


def test_failed_fetch_has_no_content_or_facts():
    assert not any(derive_outcome({
        "status": "http_error", "http_status": 403, "category": "pricing",
        "pricing_comparable_candidate_count": 4, "word_count": 900,
    }).values())


def test_only_dated_titled_unique_entries_are_publishable():
    def event(eid, day="2026-11-20", **extra):
        return {"event_id": eid, "title": "T", "published_at": day, **extra}
    outcome = derive_outcome({
        "status": "needs_review", "http_status": 200, "category": "changelog",
        "word_count": 900, "fetched_at_utc": "2026-11-30T16:25:30+00:00",
        "release_events": [
            event("a"), event("b", None), event("c"), event("c"),
            event("d", title_provenance="body_excerpt"),
            event("e", release_identity_requires_manual_review=True),
        ],
    })
    # "a" and the untitled "d"; not undated, duplicated or review-only entries.
    assert outcome["publishable_fact_count"] == 2


def test_stale_feed_has_no_publishable_facts():
    outcome = derive_outcome({
        "status": "needs_review", "http_status": 200, "category": "changelog",
        "word_count": 900, "fetched_at_utc": "2026-11-30T16:25:30+00:00",
        "release_events": [{"event_id": "a", "title": "T", "published_at": "2025-07-01"}],
    })
    assert outcome["facts_publishable"] is False


def test_body_excerpt_titles_are_labelled():
    data = changelog("<h2>2026-11-20</h2><p>This paragraph describes a change "
                     "that the publisher did not give any title.</p>")
    assert data["release_events"][0]["title_provenance"] == "body_excerpt"
