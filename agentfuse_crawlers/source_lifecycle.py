"""Per-source exclusions: publisher restrictions the crawler must not override.

Sources default to "active" (crawled). A source is skipped, with one held Item
still emitted, when it is quarantined (unresolved access restriction such as a
robots.txt rate limit), excluded (publisher terms restrict automated access),
or retired. "degraded" sources are crawled but flagged for review.
"""

import hashlib
import json
from functools import lru_cache
from importlib.resources import files

from agentfuse_crawlers.sources import load_sources

LIFECYCLE_SCHEMA = "2.0"
STATES = frozenset({"active", "degraded", "quarantined", "excluded", "retired"})
SKIPPED_STATES = {
    "quarantined": "source_quarantined",
    "excluded": "source_excluded_by_publisher_terms",
    "retired": "source_retired",
}
FIELDS = {"source_url", "state", "reason_code", "reference_url", "next_action"}
SOURCE_DATA_PATH = "data/source_lifecycle.json"


@lru_cache(maxsize=1)
def load_lifecycle_registry():
    raw = files("agentfuse_crawlers").joinpath(SOURCE_DATA_PATH).read_text(encoding="utf-8")
    data = json.loads(raw)
    if data.get("schema_version") != LIFECYCLE_SCHEMA:
        raise ValueError("Unknown source lifecycle schema")
    overrides = data.get("overrides")
    if not isinstance(overrides, dict):
        raise ValueError("Source lifecycle overrides must be an object")
    by_id = {s["id"]: s for s in load_sources()}
    for source_id, entry in overrides.items():
        source = by_id.get(source_id)
        if source is None or not isinstance(entry, dict) or set(entry) != FIELDS:
            raise ValueError("Unknown or malformed lifecycle override: " + source_id)
        if entry["source_url"] != source["url"]:
            raise ValueError("Lifecycle override URL does not match manifest: " + source_id)
        if entry["state"] not in STATES:
            raise ValueError("Unknown lifecycle state: " + source_id)
    return data


def registry_revision_sha256():
    return hashlib.sha256(json.dumps(
        load_lifecycle_registry(), sort_keys=True, ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def source_lifecycle(source):
    override = load_lifecycle_registry()["overrides"].get(source.get("id"))
    if override is not None and override["source_url"] == source.get("url"):
        return dict(override)
    return {
        "source_url": source.get("url"),
        "state": "active",
        "reason_code": "",
        "reference_url": None,
        "next_action": "",
    }


def collection_decision(source):
    """Return (allowed, status) — status is the held Item status when skipped."""
    state = source_lifecycle(source)["state"]
    if state in SKIPPED_STATES:
        return False, SKIPPED_STATES[state]
    return True, state


def source_lifecycle_summary():
    from collections import Counter

    counts = Counter(source_lifecycle(source)["state"] for source in load_sources())
    return {
        "schema_version": LIFECYCLE_SCHEMA,
        "manifest_source_count": sum(counts.values()),
        "states": dict(sorted(counts.items())),
        "crawlable": sum(n for s, n in counts.items() if s not in SKIPPED_STATES),
        "source_registry_sha256": registry_revision_sha256(),
    }
