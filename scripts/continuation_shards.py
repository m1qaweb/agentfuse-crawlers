"""Deterministic explicit-ID partition for unsigned continuation plans.

No review, plan validation, dispatch, or source selection happens here.
"""


def partition_ids(ids, max_size):
    """Preserve manifest order; never pad a bulk shard with another source.

    Return disjoint tuples of bulk shards and singleton IDs. A one-source
    remainder is rebalanced only within the requested set when possible.
    Singleton IDs require the separate single-validation path.
    """
    if type(max_size) is not int or not 2 <= max_size <= 25:
        raise ValueError('Continuation shard size must be an integer from 2 through 25')
    if (not isinstance(ids, (list, tuple)) or not ids
            or not all(isinstance(sid, str) and sid for sid in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError('Expected distinct nonempty ordered continuation IDs')
    chunks = [list(ids[i:i + max_size]) for i in range(0, len(ids), max_size)]
    if len(chunks) > 1 and len(chunks[-1]) == 1 and len(chunks[-2]) >= 3:
        chunks[-1].insert(0, chunks[-2].pop())
    singles = tuple(chunk[0] for chunk in chunks if len(chunk) == 1)
    return tuple(tuple(chunk) for chunk in chunks if len(chunk) > 1), singles
