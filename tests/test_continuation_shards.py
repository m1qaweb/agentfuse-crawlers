import pytest

from scripts.continuation_shards import partition_ids


@pytest.mark.parametrize('size', range(2, 26))
@pytest.mark.parametrize('count', (1, 2, 3, 5, 10, 11, 19, 25, 26, 50, 177, 194))
def test_partition_preserves_exact_scope_and_order(size, count):
    ids = [f'source_{i}' for i in range(count)]
    shards, singles = partition_ids(ids, size)
    assert [sid for shard in shards for sid in shard] + list(singles) == ids
    assert all(2 <= len(shard) <= size for shard in shards)
    assert len(singles) <= 1
    assert not singles or count == 1 or (size == 2 and count % 2 == 1)
    assert partition_ids(ids, size) == (shards, singles)


def test_rebalance_never_pads_scope():
    assert partition_ids(['a', 'b', 'c', 'd', 'e', 'f'], 5) == (
        (('a', 'b', 'c', 'd'), ('e', 'f')), ())
    assert partition_ids(['a', 'b', 'c'], 2) == ((('a', 'b'),), ('c',))
    assert partition_ids(['a'], 5) == ((), ('a',))


@pytest.mark.parametrize('ids,size', [
    ([], 5), (['a', 'a'], 5), (['a', ''], 5), (['a', 1], 5),
    ('ab', 5), (['a', 'b'], 1), (['a', 'b'], 26),
    (['a', 'b'], True), (['a', 'b'], 5.0), (['a', 'b'], '5'),
])
def test_invalid_inputs_are_rejected(ids, size):
    with pytest.raises(ValueError):
        partition_ids(ids, size)
