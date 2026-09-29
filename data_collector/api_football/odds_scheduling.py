"""Small deterministic request scheduler. Budgets count HTTP attempts, not fixtures."""
from collections import deque
from datetime import timedelta


ODDS_PRIORITY_NORMAL = 0
ODDS_PRIORITY_STRONG = 1
ODDS_PRIORITY_HIGH_CONFIDENCE = 2


def cooldown_hours(
    hours,
    consecutive_empty,
    priority=ODDS_PRIORITY_NORMAL,
):
    """
    Adaptive odds retry cooldown.

    The overall API budget is unchanged. Higher-priority Magicscore
    prospective matches are simply revisited sooner inside the same
    daily/cycle quota.

    Current collector window remains 6-30h before kickoff.
    """

    if priority >= ODDS_PRIORITY_HIGH_CONFIDENCE:
        if hours < 8:
            return 1
        if hours < 12:
            return 2
        if hours < 18:
            return 3
        return 4

    if priority >= ODDS_PRIORITY_STRONG:
        if hours < 8:
            return 1
        if hours < 12:
            return 2
        if hours < 18:
            return 3
        return 6

    # Existing conservative behaviour for ordinary matches.
    if hours < 8:
        return 1
    if hours < 12:
        return 2
    if hours < 18:
        return 4

    return (
        8
        if consecutive_empty >= 3
        else 6
    )


def retry_due(
    state,
    now,
    kickoff,
    priority=ODDS_PRIORITY_NORMAL,
):
    hours = (
        kickoff - now
    ).total_seconds() / 3600

    timestamps = [
        timestamp
        for timestamp in (
            state.last_attempt_at,
            state.attempt_started_at,
        )
        if timestamp is not None
    ]

    last = (
        max(timestamps)
        if timestamps
        else None
    )

    cooldown = cooldown_hours(
        hours,
        state.consecutive_empty,
        priority=priority,
    )

    minimum_hours = (
        0.5
        if priority > ODDS_PRIORITY_NORMAL
        else 6.0
    )

    return (
        minimum_hours <= hours <= 30
        and not state.quarantined_at
        and (
            last is None
            or now >= (
                last
                + timedelta(
                    hours=cooldown
                )
            )
        )
    )


class ClassBudgetPaused(Exception):
    pass


class FairRequests:
    def __init__(
        self,
        links,
        retry_ids,
        capacity,
        request_count,
        priority_by_match=None,
    ):
        self.priority_by_match = (
            priority_by_match
            or {}
        )

        self.queues = {
            False: deque(),
            True: deque(),
        }

        for link in links:
            self.queues[
                link.match_id in retry_ids
            ].append(link)

        priority_retry_present = any(
            (
                link.match_id in retry_ids
                and self.priority_by_match.get(
                    link.match_id,
                    ODDS_PRIORITY_NORMAL,
                ) > ODDS_PRIORITY_NORMAL
            )
            for link in links
        )

        # Old behaviour reserved 25% for retries.
        #
        # When a strong/HC prospective retry is waiting, reserve up to
        # 50% of the SAME cycle capacity for retry work. No additional
        # API budget is created.
        retry_budget = (
            capacity // 2
            if priority_retry_present
            else capacity // 4
        )

        self.budgets = {
            True: retry_budget,
            False: capacity - retry_budget,
        }

        # With two remaining requests, preserve one chance for each
        # class.
        if capacity >= 2:
            self.budgets[True] = max(
                1,
                self.budgets[True],
            )

            self.budgets[False] = (
                capacity
                - self.budgets[True]
            )

        self.spent = {
            False: 0,
            True: 0,
        }

        self.request_count = request_count
        self.active = None
        self.start = 0

    def __iter__(self):
        while any(self.queues.values()):
            eligible = [c for c in (False, True) if self.queues[c] and
                        (self.spent[c] < self.budgets[c] or not self.queues[not c])]
            if not eligible:
                break
            c = min(
                eligible,
                key=lambda c: (
                    -self.priority_by_match.get(
                        self.queues[c][0].match_id,
                        ODDS_PRIORITY_NORMAL,
                    ),
                    self.queues[c][0].match.start_timestamp,
                    c,
                    str(
                        self.queues[c][0].external_id
                    ),
                    self.queues[c][0].pk,
                ),
            )
            self.active = c
            self.start = self.request_count()
            yield self.queues[c].popleft()
            self.spent[c] += self.request_count() - self.start
        self.active = None

    def guard(self):
        if self.active is None:
            return
        c = self.active
        if self.queues[not c] and self.spent[c] + self.request_count() - self.start >= self.budgets[c]:
            raise ClassBudgetPaused()
