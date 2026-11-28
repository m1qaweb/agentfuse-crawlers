# Phase 6B — exact-ID shard evidence and attempt ledger (not dispatch)

P21B already validates explicit source_ids and independently reviewed exact run
plans. This extends the existing P26B archive/export/replay implementation to
disjoint 2–25-source, zero-redirect scopes. It does not dispatch a job, grant
access, generate a signature, or mark a campaign ready.

Use only after P23C/D, source-review, remote package, account/budget and other
applicable human gates have been independently satisfied. P23F pilots and
semantic review remain external gates. Use one operator and one persistent
private directory. Do not create a fresh ledger to retry an unknown attempt.
It is not a distributed lock and cannot prevent dashboard launches outside
the ledger. Do not commit the ledger, raw exports or retained HTML.

The operator first installs the actually reviewed plans/package and initializes
the ordered scope with existing plan IDs only. Example CLI structure:

    python -m scripts.staged_shard_ledger --ledger-dir /secure/shards init \
      --project-id PROJECT --plan-id REAL_PLAN_A --plan-id REAL_PLAN_B

The scope is frozen to the exact package, manifest, access and plan registry
hashes and complete ordered source selection. Every omitted source is
accounted for separately. All scopes must be current when initialized;
historical replay reconstructs the frozen as-run scope even after expiry.
An expired or changed plan cannot reserve a new attempt.

Use the audit operation with the same checkout, ledger, archive root and
evidence root. It replays the prior immutable Items and P26B raw Requests and
Logs; require exactly one reconciled primary HTTP 200 per selected ID,
correct final URL, archive and final log counts, normal closure, and no
access/transport/integrity barriers or error logs. A needs_review or
partial_capture Item is operational evidence only, not a semantic pass.

Only after independent human review of preceding evidence and all external
gates, the operator may use the reserve subcommand to write an exclusive local
intent marker for the next plan, BEFORE any independent manual scheduling
action. This tool returns ready_to_dispatch=false and performs no job action.
An unknown attempt, missing archive, duplicate job ID, out-of-order attempt,
changed evidence, or blocked predecessor prevents another reservation.
Once the actual job ID is known, record-job binds that operator-reported ID
without verifying it; never fabricate an ID. If there is no acknowledgement,
retain the unknown marker and reconcile in Zyte, not by retrying.

Archive the completed job using the existing scripts.archive_jobs. Only
where retention is permitted, the explicit export subcommand uses P26B
read-only Zyte storage GETs to save raw evidence at evidence-root/plan-id.
The audit subcommand is fully offline; it does not trust cached diagnostics.
For each reserve/export/audit supply --archive-root and --evidence-root
before the subcommand. See --help. There is no automatic next launch.

Scope/policy hashes and operator receipts are not remote signatures.
Actual original HTML, independent reviewer decisions and verified remote
deployment/budget remain necessary. No automatic fact promotion. Keep
historical held sources held unless independently resolved through the
existing reviewed continuation workflow. This is not a substitute for it.
