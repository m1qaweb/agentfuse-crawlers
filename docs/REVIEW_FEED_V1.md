# Review feed v1 (`agentfuse-review-feed-v1`)

**Status: PROPOSED.** It needs owner approval before `project-agentfuse` reads it.

One JSON file per Zyte job, produced by `scripts/export_review_feed.py`. It proposes
facts to a reviewer. It never approves, publishes or renews anything.

## Guarantees

- `reviewState` is always `PENDING_REVIEW`; `publicationApproved` is always `false`.
- One complete job only. Mixed jobs, missing sources, Items that do not match the
  source list, repeated fact ids, or a loss of more than 10% of fetched pages stop the export.
- Every fact has an official `sourceUrl`, a `checkedAt` time and a `termsReview` value.
- Excerpts are at most 280 characters. Page text is never copied.
- The same input files give the same bytes.

## Contents

| Section | One row is | Main fields |
|---|---|---|
| `job`, `scope`, `counts` | The run | job id, start time, crawler revision, previous job id, cohort, oldest changelog date |
| `sources` | A source page | `sourceId`, `provider`, `category`, `url`, `finalUrl`, `checkedAt`, `fetchOk`, `contentComplete`, `factCount`, `note`, `termsReview` |
| `changelog` | A dated release entry | `id`, `date`, `dateEvidence`, `title`, `titleIsExcerpt`, `version`, `excerpt`, `needsSummary`, `reviewFirst`, `sourceUrl`, `bodySha256` |
| `prices` | One printed rate | `id`, `label`, `labelNeedsReview`, `section`, `column`, `dimension`, `amount` (decimal string), `currency`, `currencyBasis`, `unit`, `serviceMode`, `tier`/`tierBasis`, `region`/`regionBasis`, `quote`, `pageComplete` |
| `docs` | An official docs page | `title`, `description`, `url` |
| `changes` | A difference from the previous job | `kind`, `confidence`, `title`, `excerpt`, `detail`, `alternatesWithOlderCrawl`, `reviewFirst` |
| `problems` | A source with no facts | `kind` (`moved_off_site`, `unavailable`, `skipped`), `detail` |

## Reading it correctly

- `assumed_global`, `assumed_standard` and `dollar_sign_assumed_usd` mean the page did
  not say. Show or confirm the assumption; do not drop it.
- A price with a `serviceMode` (`batch`, `fast`, ...) is never the standard price.
- `changes` are differences between two crawls, not publication dates.
  `alternatesWithOlderCrawl` marks prices that flip between crawls.
- `moved_off_site` needs a person: it can be a new host or a different product.
- A missing fact means "not read", never "removed", "free" or "unchanged".

## Rules for the AgentFuse importer

1. Review only: no catalog writes, date renewals or publication.
2. Reject any other `schemaVersion`, and any file that claims approval.
3. Map `provider`/`sourceId` to catalog ids through an owner-approved table. Unmapped
   rows are listed as unmapped, never guessed.
4. Keep facts whose `termsReview` is not `none` out of any publication step.
5. Re-importing the same job changes nothing; facts are matched by `id`.

Suggested mapping, for a reviewer to complete:

| Feed | Catalog | A person must add |
|---|---|---|
| `changelog` | `ChangelogEvent` | `type`, `recommendationImpact`, `affectedCapabilities` |
| `prices`, `unit` `per_month` / `per_user_month` | `ProductOffer` candidate | plan identity, `offerType`, `audience` |
| `prices`, token or usage units | `EvidenceClaim` candidate | `subject`, `predicate` |
| `docs` | Documentation link check | nothing |
| `changes`, `problems` | Evidence refresh worklist | the decision |

## Decisions for the owner

1. Approve this format as v1.
2. Publisher terms: `owner_decision_pending` covers Cursor, Lovable, OpenRouter, Replit
   and GitHub pages; `publisher_partly_excluded` covers publishers already excluded on
   other pages.
3. Which catalog products map to which providers.
