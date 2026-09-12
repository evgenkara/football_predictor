"""Small deterministic request scheduler. Budgets count HTTP attempts, not fixtures."""
from collections import deque
from datetime import timedelta


def cooldown_hours(hours, consecutive_empty):
    if hours < 8:
        return 1
    if hours < 12:
        return 2
    if hours < 18:
        return 4
    return 8 if consecutive_empty >= 3 else 6


def retry_due(state, now, kickoff):
    hours = (kickoff - now).total_seconds() / 3600
    timestamps = [t for t in (state.last_attempt_at, state.attempt_started_at) if t is not None]
    last = max(timestamps) if timestamps else None
    return (6 <= hours <= 30 and not state.quarantined_at and
            (last is None or now >= last + timedelta(hours=cooldown_hours(hours, state.consecutive_empty))))


class ClassBudgetPaused(Exception):
    pass


class FairRequests:
    def __init__(self, links, retry_ids, capacity, request_count):
        self.queues = {False: deque(), True: deque()}
        for link in links:
            self.queues[link.match_id in retry_ids].append(link)
        self.budgets = {True: capacity // 4, False: capacity - capacity // 4}
        # With two remaining requests, preserve one chance for each class.
        if capacity >= 2:
            self.budgets[True] = max(1, self.budgets[True])
            self.budgets[False] = capacity - self.budgets[True]
        self.spent = {False: 0, True: 0}
        self.request_count = request_count
        self.active = None
        self.start = 0

    def __iter__(self):
        while any(self.queues.values()):
            eligible = [c for c in (False, True) if self.queues[c] and
                        (self.spent[c] < self.budgets[c] or not self.queues[not c])]
            if not eligible:
                break
            c = min(eligible, key=lambda c: (self.queues[c][0].match.start_timestamp,
                                            c, str(self.queues[c][0].external_id), self.queues[c][0].pk))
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
