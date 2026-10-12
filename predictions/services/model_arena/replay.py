"""Chronological replay primitives with strict same-kickoff batching."""

from itertools import groupby


def iter_kickoff_batches(rows):
    """
    Yield all rows sharing one kickoff as an immutable batch.

    Input MUST already be ordered by:
        kickoff, match_id

    Consumers must:
        1. build/predict the complete batch;
        2. only then update state using results in the batch.
    """
    previous = None

    for kickoff, group in groupby(
        rows,
        key=lambda row: row.kickoff,
    ):
        if previous is not None and kickoff < previous:
            raise ValueError(
                "Arena replay rows are not chronologically ordered"
            )

        batch = tuple(group)

        if not batch:
            continue

        ids = [row.match_id for row in batch]
        if ids != sorted(ids):
            raise ValueError(
                "Same-kickoff batch is not ordered by match_id"
            )

        yield kickoff, batch
        previous = kickoff


def same_kickoff_summary(rows):
    groups = 0
    multi_match_groups = 0
    max_batch_size = 0

    for _, batch in iter_kickoff_batches(rows):
        size = len(batch)
        groups += 1
        max_batch_size = max(max_batch_size, size)

        if size > 1:
            multi_match_groups += 1

    return {
        "kickoff_groups": groups,
        "multi_match_kickoff_groups": multi_match_groups,
        "max_batch_size": max_batch_size,
    }
