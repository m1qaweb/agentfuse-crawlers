# Architecture

`sources.json -> lifecycle check -> robots.txt / politeness -> fetch -> extraction -> Item -> Zyte Items -> compare_exports`

## Modules

| Module | Role |
|---|---|
| `sources.py` | Loads the manifest; `select_sources()` applies category, cohort, `source_ids`, `limit`, `offset` |
| `source_lifecycle.py` + `data/source_lifecycle.json` | Per-source state: `active` (default), `degraded` (crawled, flagged), `quarantined`, `excluded`, `retired` (not fetched) |
| `robots.py` | Robots middleware: fail-closed on unreachable robots.txt, per-host `Crawl-delay` |
| `spiders/official.py` | One request per source, same-site redirect handling, status classification, Item assembly |
| `markdown_html.py` | Renders publisher-provided `.md` pages (including Markdoc tables) to HTML for the same extractor |
| `extract.py`, `quality.py` | Text, sections, tables, canonical links; capture-quality assessment |
| `release_events.py`, `recent_window.py`, `markdown_releases.py` | Dated release events and bounded recent window |
| `pricing_*.py`, `rate_units.py`, `model_labels.py` | Typed rate observations from tables and cards; large rate cards are paged |
| `documentation_scope.py`, `provider_profiles.py` | Product/page scope for docs and title-conflict detection |
| `run_context.py` | Job provenance written into every Item |
| `diagnostics.py` | Independent quality axes and reason codes on every Item |
| `extensions/coverage.py` | Job stats `agentfuse/coverage/*`, `agentfuse/run/quality_outcome` |

## Data integrity rules

- Every selected source yields exactly one Item, including skipped, denied and
  failed sources, so a job's coverage is always measurable.
- Full text is kept for any fetched page except access challenges, JS shells
  and near-empty pages, which keep only a short sample.
- `needs_review` means usable but imperfect evidence; the reason is in
  `error` and `diagnostic_reason_codes`.
- Missing currency, unit, model, region or tier blocks a price from becoming a
  comparable candidate; release dates without a year are never guessed.
- One price identity (model, dimension, unit, currency, region, tier,
  `service_mode`) with several amounts means a scope the page shows only by tab
  or region; all of them are rejected, and the whole page when it is common.
- A date inside a sentence, after the fetch day, or next to page furniture is
  never a publication date.
- `text_extraction_revision` covers page text; price, release and documentation
  parsers have their own revisions, so upgrading one never hides a page change.
- `review_status=unverified` and `approved_for_advisor=false` on every Item:
  crawled content is untrusted data and must be reviewed before use.
- Each Item's `run_context` records cohort, selection and manifest SHA-256 and
  package fingerprint so exports from different scopes are not mis-compared.

## Limits

Each source is one configured page, not a whole docs tree. Pages that render
only with JavaScript, or sit behind login/bot challenges, are reported rather
than worked around. A changelog page contains history; changes are detected
against previous snapshots, not inferred from crawl time.
