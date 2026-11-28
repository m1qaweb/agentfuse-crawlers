"""Offline scope regressions: all publisher decisions here are synthetic."""
from copy import deepcopy

import pytest

from scripts import prepare_reviewed_continuation as m


def fixture(monkeypatch, indices):
    cats = ['pricing'] * 177 + ['documentation'] * 194 + ['changelog'] * 89
    sources = [dict(id=f'source_{i}', provider=f'Provider {i}', category=cat,
                    url=f'https://example{i}.com/page') for i, cat in enumerate(cats)]
    history = [dict(s, acquisition_state='http_200' if i < 200 else
                    'redirect_deferred' if i < 251 else 'no_primary_response',
                    hold_reasons=['ordinary_redirect'] if i == 200 else [],
                    containment_group=s['id']) for i, s in enumerate(sources)]
    monkeypatch.setattr(m, 'HISTORY_SHA', m.digest(history))
    monkeypatch.setattr(m, 'HISTORICAL_MANIFEST_SHA', m.digest(sources))
    groups = {s['id']: s['id'] for s in sources}
    scope = {'kind': m.FRESH_SCOPE_KIND, 'current_manifest_sha256': m.digest(sources),
             'targets': [{'source_id': sources[i]['id'], 'source_url': sources[i]['url'],
                          'hold_resolution_note': ''} for i in reversed(indices)]}
    access = {'reviews': {}}
    for t in scope['targets']:
        access['reviews'][t['source_id']] = {
            'source_url': t['source_url'], 'decision': 'allowed_reviewed', 'evidence_note': ''}
    return scope, history, sources, groups, access, {'plans': {}}, 'a' * 64


def build(args, size=10):
    return m.build(*args, lambda s: (s['id'] in args[4]['reviews'], 'missing_review'),
                   shard_size=size)


def test_fresh_250_mixed_scope_has_25_exact_unsigned_shards(monkeypatch):
    indices = [*range(100), *range(201, 301), *range(371, 421)]
    args = fixture(monkeypatch, indices)
    report, draft = build(args)
    assert report['kind'] == 'reviewed_fresh_campaign_preparation_NOT_AUTHORIZATION'
    assert report['requested_count'] == 250
    assert report['requested_by_category'] == {'pricing': 100, 'documentation': 100, 'changelog': 50}
    assert report['historical_http_200_recapture_requested_count'] == 100
    assert report['historically_missing_requested_count'] == 150
    assert report['conditional_cumulative_http_200_ceiling'] == 350
    assert report['unsigned_plan_count'] == 25
    exact = []
    for pid, plan in draft['plans'].items():
        assert pid.startswith('fresh_campaign_')
        ids = plan['source_ids']
        exact.extend(ids)
        assert ids == plan['authorized_source_ids'] and len(ids) == 10
        assert plan['max_primary_requests'] == len(ids) and plan['max_redirects_per_source'] == 0
        assert plan['approved_by'] == plan['reviewed_at_utc'] == plan['expires_at_utc'] == ''
        assert plan['publisher_policy_review_attested'] is False
        assert plan['selection_ids_sha256'] == m.digest(ids)
    assert exact == [f'source_{i}' for i in indices]
    held = report['staged_scope']['unrequested_source_ids']
    assert len(held) == 210 and set(exact).isdisjoint(held)
    assert set(exact + held) == {s['id'] for s in args[2]}
    assert report['ready_to_dispatch'] is False and report['new_primary_requests_authorized_by_tool'] == 0


@pytest.mark.parametrize('bad', ['missing_review', 'migration', 'existing_plan', 'historical_hold'])
def test_fresh_scope_withholds_drafts_on_real_policy_boundary_shape(monkeypatch, bad):
    args = fixture(monkeypatch, [0, 1, 201, 202])
    if bad == 'missing_review':
        args[4]['reviews'].pop('source_0')
    elif bad == 'migration':
        next(t for t in args[0]['targets'] if t['source_id'] == 'source_0')['source_url'] += '/new'
    elif bad == 'existing_plan':
        args[5]['plans']['existing'] = {'category': 'pricing', 'cohort': 'all',
                                        'collection_mode': 'validation'}
    elif bad == 'historical_hold':
        args[3]['source_0'] = args[3]['source_200']
    report, draft = build(args)
    assert draft is None and report['unsigned_plan_count'] == 0
    assert report['ready_to_dispatch'] is False
    if bad == 'historical_hold':
        row = next(r for r in report['targets'] if r['source_id'] == 'source_0')
        assert row['inherited_holds'] == {'source_200': ['ordinary_redirect']}
        assert 'historical_group_hold_disposition_missing_from_review' in row['blockers']


def test_fresh_cannot_use_legacy_full_category_mode(monkeypatch):
    args = fixture(monkeypatch, [0, 1])
    with pytest.raises(ValueError, match='explicit bounded shard'):
        build(args, None)
    args[0]['kind'] = m.SCOPE_KIND
    with pytest.raises(ValueError, match='previously acquired'):
        build(args)


def test_fresh_scope_is_explicit_bounded_and_rejects_oversized(monkeypatch):
    args = fixture(monkeypatch, range(301))
    with pytest.raises(ValueError, match='count bound'):
        build(args)
    args = fixture(monkeypatch, [0, 1])
    args[0]['targets'].append(deepcopy(args[0]['targets'][0]))
    with pytest.raises(ValueError, match='duplicate'):
        build(args)


def test_fresh_empty_registry_is_review_only_and_singletons_stay_separate(monkeypatch):
    args = fixture(monkeypatch, [0, 1, 371])
    args[4]['reviews'].clear()
    report, draft = build(args)
    assert draft is None and report['current_review_ready_count'] == 0
    assert report['staged_scope']['separate_single_validation_ids'] == ['source_371']
    assert report['staged_scope']['single_validation_access_not_evaluated'] is True
    assert report['new_primary_requests_authorized_by_tool'] == 0


def test_continuation_metrics_unchanged(monkeypatch):
    args = fixture(monkeypatch, [201, 202])
    args[0]['kind'] = m.SCOPE_KIND
    report, draft = build(args)
    assert report['kind'] == 'reviewed_continuation_preparation_NOT_AUTHORIZATION'
    assert report['conditional_cumulative_http_200_ceiling'] == 202
    assert 'historical_http_200_recapture_requested_count' not in report
    assert list(draft['plans'])[0].startswith('continuation_')
