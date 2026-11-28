"""Private exact-ID shard sequence ledger and P26B evidence adapter.

This is NOT a launcher, scheduler, publisher approval or full-campaign GO gate.
Use only a frozen independently reviewed as-run package and one operator.
No network except the explicitly requested read-only completed-job export.
"""
import argparse
import re
from pathlib import Path

from agentfuse_crawlers import validation_access as policy
from agentfuse_crawlers.run_context import manifest_sha256, package_fingerprint, selection_ids_sha256
from agentfuse_crawlers.source_lifecycle import registry_revision_sha256
from agentfuse_crawlers.sources import load_sources, select_sources
from scripts import p26b_campaign_evidence as evidence
from scripts.archive_jobs import JOB_ID, SPIDERS, archive_path, load_archive
from scripts.p25_launch_full_campaign import _exclusive_json
from scripts.plan_documentation_children import _private_new_directory

SCOPE_KIND = "staged_exact_id_scope_NOT_AUTHORIZATION"
EVIDENCE_KIND = "staged_exact_id_shard_evidence_NOT_ACCURACY"
ATTEMPT = "OPERATOR_ATTEMPT_RESERVED_NOT_DISPATCHED"
BOUND = "OPERATOR_REPORTED_JOB_NOT_VERIFIED"
ATTEMPT_SUFFIX = ".ATTEMPTED_NO_BLIND_RETRY.json"
JOB_SUFFIX = ".OPERATOR_REPORTED_JOB.json"


def _check_authorization(shard, package, *, now, access, plans):
    args = shard["spider_args"]
    selected = select_sources(shard["category"], "all", source_ids=args["source_ids"])
    result = policy.authorize_bulk_run(
        selected=selected, category=shard["category"], cohort="all",
        collection_mode="validation", plan_id=shard["plan_id"],
        expected_plan_sha256=args["expected_bulk_plan_sha256"],
        expected_package_sha256=package, current_package_sha256=package,
        access_registry=access, run_plans=plans, now=now,
    )
    if (result["authorized_source_ids"] != frozenset(shard["source_ids"])
            or result["max_primary_requests"] != len(shard["source_ids"])
            or result["max_redirects_per_source"] != 0):
        raise ValueError("Shard does not match existing exact reviewed scope")
    return selected


def build_scope(plan_ids, project, *, now=None, access=None, plans=None):
    """Freeze existing reviewed plans only; never compile or sign a plan."""
    clock = policy._now(now)
    access = policy.load_access_registry() if access is None else access
    plans = policy.load_run_plan_registry() if plans is None else plans
    policy.validate_access_registry(access, now=clock)
    policy.validate_plan_registry(plans, now=clock)
    if not isinstance(project, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", project):
        raise ValueError("Invalid Zyte project ID")
    if (not isinstance(plan_ids, list) or not 1 <= len(plan_ids) <= 230
            or any(not isinstance(pid, str) or pid not in plans["plans"] for pid in plan_ids)
            or len(set(plan_ids)) != len(plan_ids)):
        raise ValueError("Explicit distinct existing plan IDs required")
    package = package_fingerprint()
    manifest = load_sources()
    if len(manifest) != 460:
        raise ValueError("Staged scope requires the 460-source inventory")
    used, shards = set(), []
    for pid in plan_ids:
        plan = plans["plans"][pid]
        ids = plan["source_ids"]
        if (not 2 <= len(ids) <= 25 or plan["cohort"] != "all"
                or ids != plan["authorized_source_ids"] or used.intersection(ids)
                or plan["max_redirects_per_source"] != 0):
            raise ValueError("Only disjoint exact 2..25-source zero-redirect shards supported")
        shard = {
            "plan_id": pid, "category": plan["category"], "source_ids": ids,
            "spider": next(name for name, cat in SPIDERS.items() if cat == plan["category"]),
            "spider_args": {
                "cohort": "all", "collection_mode": "validation",
                "source_ids": ",".join(ids), "bulk_run_plan_id": pid,
                "expected_bulk_plan_sha256": policy.digest(plan),
                "expected_deployment_package_sha256": package,
            },
        }
        _check_authorization(shard, package, now=clock, access=access, plans=plans)
        used.update(ids)
        shards.append(shard)
    scope = {
        "kind": SCOPE_KIND, "project": project, "frozen_at_utc": clock.isoformat(),
        "package_sha256": package, "manifest_sha256": manifest_sha256(manifest),
        "source_registry_sha256": registry_revision_sha256(),
        "access_registry_sha256": policy.digest(access),
        "plan_registry_sha256": policy.digest(plans), "shards": shards,
        "unselected_source_ids": [s["id"] for s in manifest if s["id"] not in used],
        "approved_for_advisor": False, "ready_to_dispatch": False,
    }
    scope["scope_sha256"] = policy.digest(scope)
    return scope


def initialize(ledger, plan_ids, project, *, now=None):
    scope = build_scope(plan_ids, project, now=now)
    root = _private_new_directory(ledger)
    _exclusive_json(root / "scope.json", scope)
    return scope


def _load_scope(ledger):
    root = Path(ledger)
    if (not root.is_dir() or any(p.is_symlink() for p in (root, *root.parents))
            or root.stat().st_mode & 0o077):
        raise ValueError("Use one persistent owner-only non-symlink ledger")
    scope = evidence._object(evidence._read_file(root / "scope.json", evidence.JSON_LIMIT))
    if scope.get("kind") != SCOPE_KIND or not isinstance(scope.get("shards"), list):
        raise ValueError("Invalid frozen shard scope")
    try:
        expected = build_scope([s["plan_id"] for s in scope["shards"]], scope["project"],
                               now=policy._utc(scope["frozen_at_utc"]))
    except (TypeError, KeyError) as exc:
        raise ValueError("Malformed frozen shard scope") from exc
    if scope != expected:
        raise ValueError("Frozen scope or installed as-run package changed")
    allowed_names = {"scope.json"} | {
        s["plan_id"] + suffix for s in scope["shards"] for suffix in (ATTEMPT_SUFFIX, JOB_SUFFIX)
    }
    if any(p.name not in allowed_names or p.is_symlink() or not p.is_file()
           for p in root.iterdir()):
        raise ValueError("Unknown or unsafe file in immutable attempt ledger")
    return root, scope


def _marker(scope, shard):
    return {"scope_sha256": scope["scope_sha256"], "plan_id": shard["plan_id"],
            "project": scope["project"], "spider_args": shard["spider_args"]}


def _read_attempt(root, scope, shard):
    path = root / (shard["plan_id"] + ATTEMPT_SUFFIX)
    raw = evidence._read_file(path, evidence.JSON_LIMIT)
    row = evidence._object(raw)
    at = policy._utc(row.get("attempted_at_utc"))
    if (row != {**_marker(scope, shard), "status": ATTEMPT,
                "attempted_at_utc": row["attempted_at_utc"]}
            or at < policy._utc(scope["frozen_at_utc"])):
        raise ValueError("Attempt marker does not bind the exact frozen shard")
    _check_authorization(shard, scope["package_sha256"], now=at,
                         access=policy.load_access_registry(), plans=policy.load_run_plan_registry())
    return at, raw


def _read_bound(root, scope, shard):
    raw = evidence._read_file(root / (shard["plan_id"] + JOB_SUFFIX), evidence.JSON_LIMIT)
    row = evidence._object(raw)
    job_id = row.get("job_id")
    if (not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id)
            or job_id.split("/")[0] != scope["project"]
            or row != {**_marker(scope, shard), "status": BOUND, "job_id": job_id}):
        raise ValueError("Reported job does not bind the exact project/shard")
    return job_id, raw


def load_context(root, scope, shard, archive_root):
    """Reconstruct exact policy at the attempt time; verify the Items archive."""
    at, attempt_raw = _read_attempt(root, scope, shard)
    job_id, accepted_raw = _read_bound(root, scope, shard)
    archive = archive_path(archive_root, job_id)
    envelope_raw = evidence._read_file(archive / "envelope.json", evidence.JSON_LIMIT)
    for name in ("index.json", "items.jsonl.gz"):
        path = archive / name
        if not path.is_file() or any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError("Missing or symlinked archive component")
        if path.stat().st_size > 32_000_000:
            raise ValueError("Shard archive exceeds private evidence size bound")
    envelope, rows = load_archive(archive)
    job = envelope["job"]
    if (job.get("job_id") != job_id or job.get("spider") != shard["spider"]
            or job.get("category") != shard["category"] or job.get("state") != "finished"
            or job.get("spider_args") != shard["spider_args"]
            or job.get("unrecorded_argument_names") != []
            or job.get("expected_item_count") != len(rows)
            or envelope.get("approved_for_advisor") is not False):
        raise ValueError("Items archive does not identify the reported exact shard")
    selected = select_sources(shard["category"], "all", source_ids=shard["spider_args"]["source_ids"])
    sources = {s["id"]: s for s in selected}
    seen = set()
    for row in rows:
        sid = row.get("source_id")
        source = sources.get(sid)
        fields = {
            "zyte_job_id": job_id, "spider_name": shard["spider"],
            "category": shard["category"], "collection_mode": "validation",
            "requested_cohort": "all", "run_scope_explicit": True,
            "selection_source_count": len(selected),
            "selection_ids_sha256": selection_ids_sha256(selected),
            "manifest_sha256": scope["manifest_sha256"],
            "source_registry_sha256": scope["source_registry_sha256"],
            "deployment_revision": scope["package_sha256"],
            "deployment_revision_kind": "package_py_json_sha256_v1",
            "bulk_access_registry_sha256": scope["access_registry_sha256"],
            "bulk_run_plan_registry_sha256": scope["plan_registry_sha256"],
            "bulk_run_plan_id": shard["plan_id"],
            "bulk_run_plan_sha256": shard["spider_args"]["expected_bulk_plan_sha256"],
            "bulk_gate_decision": "exact_git_reviewed_bounded_run_plan",
            "validation_scope": "bulk_reviewed_plan_required",
            "bulk_source_authorized_by_reviewed_plan": True,
            "approved_for_advisor": False, "review_status": "unverified",
        }
        if (source is None or sid in seen or row.get("source_url") != source["url"]
                or row.get("provider") != source["provider"]
                or any(row.get(k) != v for k, v in fields.items())):
            raise ValueError("Item provenance/identity differs from exact as-run shard")
        seen.add(sid)
    plan = policy.load_run_plan_registry()["plans"][shard["plan_id"]]
    return {
        "evidence_kind": EVIDENCE_KIND, "strict_shard": True,
        "package_sha256": scope["package_sha256"],
        "job": job, "items": rows, "sources": sources, "target_ids": set(sources),
        "plan": plan, "reviews": policy.load_access_registry()["reviews"], "attempted_at": at,
        "bindings": {"scope_sha256": scope["scope_sha256"], "plan_id": shard["plan_id"],
                     "category": shard["category"], "job_id": job_id,
                     "attempt_receipt_sha256": evidence.sha(attempt_raw),
                     "scheduled_receipt_sha256": evidence.sha(accepted_raw),
                     "items_envelope_sha256": evidence.sha(envelope_raw)},
    }


def _clean(report, count):
    return (report.get("issues") == {} and report.get("log_error_or_critical_records") == 0
            and report.get("target_primary_urls_observed") == count
            and report.get("recorded_primary_gets") == count
            and report.get("items_observed") == count
            and report.get("missing_manifest_ids") == []
            and report.get("target_without_primary_get_ids") == [])


def audit(ledger, archive_root, evidence_root):
    root, scope = _load_scope(ledger)
    rows, jobs, blocked, next_id, previous_finish = [], set(), False, None, None
    for shard in scope["shards"]:
        pid = shard["plan_id"]
        attempted = (root / (pid + ATTEMPT_SUFFIX)).exists()
        bound = (root / (pid + JOB_SUFFIX)).exists()
        state, report = "not_attempted", None
        if attempted or bound:
            if blocked or next_id is not None:
                state = "out_of_sequence_attempt"
            elif not attempted or not bound:
                state = "unknown_attempt_NO_RETRY"
            else:
                try:
                    ctx = load_context(root, scope, shard, archive_root)
                    job = ctx["job"]["job_id"]
                    if job in jobs or (previous_finish is not None and ctx["attempted_at"] < previous_finish):
                        raise ValueError("Duplicate or overlapping job sequence")
                    jobs.add(job)
                    report = evidence.replay_evidence(ctx, Path(evidence_root) / pid)
                    previous_finish = evidence._ms_to_time(ctx["job"]["finished_time_ms"])
                    state = "operational_evidence_reconciled_NOT_ACCURACY" if _clean(
                        report, len(shard["source_ids"])) else "operational_evidence_hold"
                except (OSError, ValueError, TypeError, KeyError):
                    state = "missing_or_invalid_evidence_NO_RETRY"
            if state != "operational_evidence_reconciled_NOT_ACCURACY":
                blocked = True
        elif not blocked and next_id is None:
            next_id = pid
        rows.append({"plan_id": pid, "source_ids": shard["source_ids"],
                     "state": state, "diagnostics": report})
    return {
        "kind": "staged_shard_sequence_audit_NOT_GO", "scope_sha256": scope["scope_sha256"],
        "rows": rows, "unselected_source_ids": scope["unselected_source_ids"],
        "sequence_blocked": blocked, "next_plan_id_FOR_REVIEW_ONLY": None if blocked else next_id,
        "all_shards_operationally_reconciled": not blocked and next_id is None,
        "previous_finished_at_utc": previous_finish.isoformat() if previous_finish else None,
        "ready_to_dispatch": False, "approved_for_advisor": False, "jobs_created": 0,
    }


def reserve_next(ledger, archive_root, evidence_root, plan_id, *, now=None):
    """Exclusive local marker BEFORE an independent operator's manual attempt.

    This records intent only. It cannot authorize dispatch or prove external
    canary, deployment, budget, publisher-rights or semantic review gates.
    """
    root, scope = _load_scope(ledger)
    report = audit(root, archive_root, evidence_root)
    if report["next_plan_id_FOR_REVIEW_ONLY"] != plan_id:
        raise ValueError("NO-GO: previous evidence incomplete or shard out of order")
    shard = next(s for s in scope["shards"] if s["plan_id"] == plan_id)
    clock = policy._now(now)
    if (clock < policy._utc(scope["frozen_at_utc"])
            or (report["previous_finished_at_utc"] and
                clock < policy._utc(report["previous_finished_at_utc"]))):
        raise ValueError("NO-GO: attempt clock predates frozen scope or predecessor")
    _check_authorization(shard, scope["package_sha256"], now=clock,
                         access=policy.load_access_registry(), plans=policy.load_run_plan_registry())
    marker = {**_marker(scope, shard), "status": ATTEMPT, "attempted_at_utc": clock.isoformat()}
    _exclusive_json(root / (plan_id + ATTEMPT_SUFFIX), marker)
    return {"status": ATTEMPT, "plan_id": plan_id, "ready_to_dispatch": False, "jobs_created": 0}


def record_job(ledger, plan_id, job_id):
    """Record operator-supplied actual job ID; archive replay must verify it."""
    root, scope = _load_scope(ledger)
    shard = next((s for s in scope["shards"] if s["plan_id"] == plan_id), None)
    if (shard is None or not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id)
            or job_id.split("/")[0] != scope["project"]):
        raise ValueError("Invalid shard/job identity")
    _read_attempt(root, scope, shard)
    for other in scope["shards"]:
        if (root / (other["plan_id"] + JOB_SUFFIX)).exists():
            if _read_bound(root, scope, other)[0] == job_id:
                raise ValueError("Job ID already recorded in this ledger")
    _exclusive_json(root / (plan_id + JOB_SUFFIX),
                    {**_marker(scope, shard), "status": BOUND, "job_id": job_id})
    return {"status": BOUND, "job_id": job_id, "ready_to_dispatch": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger-dir", type=Path, required=True)
    parser.add_argument("--archive-root", type=Path)
    parser.add_argument("--evidence-root", type=Path)
    sub = parser.add_subparsers(dest="mode", required=True)
    init = sub.add_parser("init")
    init.add_argument("--project-id", required=True)
    init.add_argument("--plan-id", action="append", required=True)
    for command in ("reserve", "record-job", "export"):
        mode = sub.add_parser(command)
        mode.add_argument("--plan-id", required=True)
        if command == "record-job":
            mode.add_argument("--job-id", required=True)
    sub.add_parser("audit")
    args = parser.parse_args()
    if args.mode == "init":
        scope = initialize(args.ledger_dir, args.plan_id, args.project_id)
        result = {"status": SCOPE_KIND, "scope_sha256": scope["scope_sha256"],
                  "shards": len(scope["shards"]), "ready_to_dispatch": False}
    elif args.mode == "record-job":
        result = record_job(args.ledger_dir, args.plan_id, args.job_id)
    else:
        if args.archive_root is None or args.evidence_root is None:
            parser.error("archive-root and evidence-root required")
        if args.mode == "audit":
            result = audit(args.ledger_dir, args.archive_root, args.evidence_root)
        elif args.mode == "reserve":
            result = reserve_next(args.ledger_dir, args.archive_root, args.evidence_root, args.plan_id)
        else:
            # Explicitly requested read-only export of a completed job ONLY.
            root, scope = _load_scope(args.ledger_dir)
            shard = next((s for s in scope["shards"] if s["plan_id"] == args.plan_id), None)
            if shard is None:
                raise ValueError("Unknown exact shard")
            result = evidence.export_evidence(load_context(root, scope, shard, args.archive_root),
                                              args.evidence_root / args.plan_id)
    import json
    print(json.dumps(result, sort_keys=True, ensure_ascii=False))


if __name__ == "__main__":
    main()
