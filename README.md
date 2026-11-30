# AgentFuse Crawlers

Scrapy 2.18 project for Zyte Scrapy Cloud that collects current, publicly
available AI provider **documentation, pricing pages and changelogs** from a
fixed manifest of official HTTPS URLs (`agentfuse_crawlers/data/sources.json`,
460 sources). Output is structured evidence (text, sections, tables, typed
price observations, dated release events) for later review; nothing is
published automatically.

## Spiders and arguments

| Spider | Scope |
|---|---|
| `official_sources` | All categories in one job (recommended) |
| `official_documentation` / `official_pricing` / `official_changelogs` | One category |

All spider arguments are optional and only **filter** the manifest; none adds URLs.

| Argument | Values | Default |
|---|---|---|
| `cohort` | `all` (every crawlable source), `priority` (curated 100, `data/priority_sources.json`), `proven` (9 long-tested), `candidate` (all minus proven) | `all` |
| `source_ids` | Comma-separated IDs from `sources.json` | — |
| `limit` / `offset` | Slice of the selection, in manifest order | all / 0 |
| `pricing_table_offset` / `pricing_table_limit` | Page through very large rate cards | 0 / 64 |

Daily 100-source job: spider `official_sources`, argument `cohort=priority`.
Full inventory: `official_sources` with no arguments (about 5 minutes locally;
crawl-delay and AutoThrottle can make it longer on Zyte).

## What is enforced

- **robots.txt** (`agentfuse_crawlers/robots.py`): obeyed for every host. A
  robots.txt that returns 5xx/429 or cannot be fetched means *disallow all*
  for that host (RFC 9309). `Crawl-delay` is honored per host. Denied sources
  still emit an Item with `status=robots_or_policy_denied`.
- **Publisher restrictions** (`data/source_lifecycle.json`): sources whose
  terms forbid automated access are `excluded` and never fetched; unresolved
  access problems are `quarantined`. Both emit a no-fetch Item with the reason
  and reference URL.
- **Rate limiting**: one request at a time per domain, 3 s base delay,
  AutoThrottle (up to 30 s), 429 is never retried, 40 s timeout.
- **Freshness**: no HTTP cache, `Cache-Control: no-cache`, new request per run.
- **Redirects**: source pages follow at most 3 HTTPS redirects within the same
  site; off-site redirects are reported (`rejected_redirect`), not followed.
- **No bypassing**: no login, CAPTCHA solving, proxies, JS rendering or paid
  Zyte features. Login walls and JS shells are reported as `needs_review`.

## Item statuses

`captured` (complete, substantive), `partial_capture` (truncated or paged),
`needs_review` (usable text kept, quality concern recorded in `error` and
`diagnostic_reason_codes`), `http_error`, `fetch_error`, `rejected_redirect`,
`redirect_needs_review`, `robots_or_policy_denied`, `source_access_limited`,
`source_quarantined`, `source_excluded_by_publisher_terms`. Job stats
`agentfuse/coverage/*` count expected, reported, captured and missing sources.

Every Item also answers three separate questions. They are mechanical checks,
never approval (`approved_for_advisor` stays `false`):

| Field | Meaning |
|---|---|
| `fetch_ok` | A 2xx page was read |
| `content_complete` | Its current content was kept whole (old changelog history may be cut) |
| `facts_publishable`, `publishable_fact_count` | Clean facts ready for human review: unambiguous prices, or dated, titled, uniquely identified releases |

## Local use

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt -e .
python -m pytest -q
scrapy crawl official_sources -a cohort=priority -O output/priority.jsonl
```

## Reviewing Zyte exports

Download a job's **Items** as JSON or JSON Lines, then:

```bash
python -m scripts.compare_exports --current output/today.json \
    --previous output/yesterday.json --out-dir output/review
```

Every page that returned text is compared, including `needs_review` and
`partial_capture` pages; each change carries `comparison_confidence`
(`full` when both snapshots are complete, otherwise `partial`). Removals are
only reported between complete snapshots. A parser upgrade resets only the typed
price, release and scope comparison (`typed_comparison` =
`baseline_reset_parser_changed`); page text is still compared, and changed
price text is queued as `displayed_price_changed`. The scope is reconstructed from each
Item's `run_context`. Outputs are
`status.csv`, `changes.csv`, `section_changes.csv`, `review_queue.jsonl`,
`snapshots.jsonl` and `summary.json`. A first run is a baseline, not a list of
new announcements. `python -m scripts.download_zyte --job-id <id>` archives a
job's Items (needs `ZYTE_SCRAPY_CLOUD_API_KEY`).

## Review feed for AgentFuse

```bash
python -m scripts.export_review_feed --current items_5.json --previous items_4.json     --history items_3.json --out output/feed/2026-11-30.json
```

Writes one versioned JSON file (`agentfuse-review-feed-v1`) with clean changelog
entries, prices, docs links, changes and problems, each with its official URL and
check time. It is always `PENDING_REVIEW`. Incomplete jobs are refused. Facts with
`termsReview` other than `none` must not be published until the owner decides.
`--cohort all` covers every source; the default is the 100 priority sources.

## Deployment

Zyte deploys from GitHub `main` (`scrapinghub.yml`, stack
`scrapy:2.18-20260824`, legacy egg build). CI builds the egg, checks spider
registration and politeness settings, runs the synthetic extraction replay and
the unit tests.

Extraction details: [ARCHITECTURE.md](ARCHITECTURE.md),
[release events](docs/RELEASE_EVENTS_V1.md),
[recent changelog window](docs/RECENT_CHANGELOG_CAPTURE_PR03.md),
[pricing evidence](docs/PR04_PRICING_EVIDENCE.md).
