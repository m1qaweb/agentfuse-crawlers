"""Strict offline manifest; spider arguments select source IDs, never arbitrary URLs."""

import json
import re
from functools import lru_cache
from importlib.resources import files
from urllib.parse import urlsplit

VALID_CATEGORIES = frozenset({'documentation', 'pricing', 'changelog'})
VALID_COHORTS = frozenset({'all', 'proven', 'candidate', 'priority'})
ID_PATTERN = re.compile(r'^[a-z][a-z0-9_]{2,80}$')


def _read_json(name):
    return json.loads(
        files('agentfuse_crawlers').joinpath('data', name).read_text(encoding='utf-8')
    )


@lru_cache(maxsize=1)
def _load_sources():
    sources = _read_json('sources.json')
    if not isinstance(sources, list) or not sources:
        raise ValueError('Expected a nonempty list of sources')
    ids, urls = set(), set()
    for entry in sources:
        if not isinstance(entry, dict) or set(entry) != {'id', 'provider', 'category', 'url'}:
            raise ValueError(f'Invalid source entry: {entry!r}')
        if not all(isinstance(entry[k], str) and entry[k].strip() for k in entry):
            raise ValueError(f'Empty source value: {entry!r}')
        if not ID_PATTERN.fullmatch(entry['id']):
            raise ValueError(f'Invalid source ID: {entry["id"]!r}')
        if entry['id'] in ids or entry['url'] in urls:
            raise ValueError('Duplicate ID or URL in source manifest')
        ids.add(entry['id'])
        urls.add(entry['url'])
        if entry['category'] not in VALID_CATEGORIES:
            raise ValueError(f'Invalid category: {entry["category"]}')
        parsed = urlsplit(entry['url'])
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username
                or parsed.password or parsed.port not in (None, 443)
                or parsed.query or parsed.fragment
                or parsed.hostname in {'localhost', '127.0.0.1', '::1'}):
            raise ValueError(f'Unsafe source URL: {entry["url"]}')
    return tuple(sources)


def load_sources():
    return [dict(s) for s in _load_sources()]


def _load_id_list(name):
    ids = _read_json(name)
    known = {source['id'] for source in _load_sources()}
    if not isinstance(ids, list) or len(set(ids)) != len(ids) or not set(ids) <= known:
        raise ValueError(f'Invalid source ID list: {name}')
    return frozenset(ids)


def load_proven_source_ids():
    """The original nine sources with early successful crawls."""
    return _load_id_list('proven_sources.json')


def load_priority_source_ids():
    """Curated cross-category set for the daily crawl."""
    return _load_id_list('priority_sources.json')


def select_sources(category, cohort='all', source_ids=None, limit=None, offset=0):
    """Stable batches from fixed allowed URLs; never discover arbitrary targets.

    category=None selects every category (used by the combined spider).
    """
    if category is not None and category not in VALID_CATEGORIES:
        raise ValueError('Unknown category')
    if cohort not in VALID_COHORTS:
        raise ValueError('cohort must be all, priority, proven, or candidate')
    sources = load_sources()
    available = {s['id'] for s in sources}
    if source_ids is not None:
        if isinstance(source_ids, str):
            source_ids = [s.strip() for s in source_ids.split(',') if s.strip()]
        source_ids = set(source_ids)
        if not source_ids or not source_ids <= available:
            raise ValueError(f'Unknown or empty source selection: {sorted(source_ids - available)}')
    if cohort == 'priority':
        members = load_priority_source_ids()
    elif cohort in ('proven', 'candidate'):
        proven = load_proven_source_ids()
        members = {s['id'] for s in sources if (s['id'] in proven) == (cohort == 'proven')}
    else:
        members = available
    filtered = [s for s in sources
                if (category is None or s['category'] == category)
                and s['id'] in members
                and (source_ids is None or s['id'] in source_ids)]
    if isinstance(offset, bool) or not str(offset).isdigit():
        raise ValueError('offset must be a non-negative integer')
    offset = int(offset)
    if limit is not None:
        if isinstance(limit, bool) or not str(limit).isdigit() or int(limit) < 1:
            raise ValueError('limit must be a positive integer')
        filtered = filtered[offset:offset + int(limit)]
    else:
        filtered = filtered[offset:]
    if not filtered:
        raise ValueError('Selection contains no sources; check category/cohort/source_ids')
    return filtered
