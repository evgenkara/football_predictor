"""Local daily arbitration for scheduled consumers; debit before transport.

The shell owns the long collection lock. A separate short ledger lock makes
charges atomic even for overlapping clients. Lost responses are never refunded.
"""
import fcntl
import json
import os
from .archive_policy import LIVE_CONSUMERS, SAFETY_RESERVE
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path


def configured_daily_limit():
    """Operator may select 75k only after the provider entitlement is active."""
    raw = os.getenv("API_FOOTBALL_DAILY_LIMIT", "7500")
    if raw not in ("7500", "75000"):
        raise ValueError("API_FOOTBALL_DAILY_LIMIT must be 7500 or 75000")
    return int(raw)


# One shared policy for collector and archive; keep the name for compatibility.
from .paid_quota_policy import (
    active as paid_quota_active,
    share_floor as paid_shared_floor,
    priority_floor as paid_priority_floor,
)


class QuotaPaused(Exception):
    def __init__(self, reason, remaining=None):
        self.reason = reason
        self.remaining = remaining
        super().__init__(reason)


class DailyQuota:
    def __init__(self, path, consumer, limits):
        self.path = Path(path)
        self.daily_limit = configured_daily_limit()
        self.consumer = consumer
        self.limits = limits
        if consumer not in limits or any(type(n) is not int or n < 0 for n in limits.values()):
            raise ValueError('Invalid quota consumer/budgets')
        # Keep accepting the established 7.5k fallback allocation. Its hard
        # runtime floor below is 1,000, so nominal caps may not all be spent.
        if sum(limits.values()) > self.daily_limit - 500:
            raise ValueError('Budgets exceed configured daily limit minus safety margin')

    @classmethod
    def from_environment(cls):
        path = os.getenv('API_FOOTBALL_QUOTA_LEDGER')
        if not path:
            return None
        return cls(path, os.environ['API_FOOTBALL_QUOTA_CONSUMER'],
                   json.loads(os.environ['API_FOOTBALL_QUOTA_BUDGETS']))

    @contextmanager
    def state(self):
        day = datetime.now(timezone.utc).date().isoformat()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with Path(str(self.path) + '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            # First installation has no trustworthy remaining quota. Persist a
            # closed day; the next UTC reset permits the normal daily allowance.
            state = json.loads(self.path.read_text()) if self.path.exists() else {
                'day': day, 'remaining': 0, 'used': {}}
            if (not isinstance(state.get('used'), dict)
                    or type(state.get('remaining')) is not int
                    or not 0 <= state['remaining'] <= self.daily_limit
                    or any(type(v) is not int or v < 0 for v in state['used'].values())):
                raise ValueError('Invalid quota ledger; refusing requests')
            if date.fromisoformat(state['day']).isoformat() != state['day']:
                raise ValueError('Invalid quota ledger date')
            if state['day'] > day:
                raise ValueError('Quota ledger is in the future')
            if state['day'] < day:
                # Capture the final prior-day accounting before the existing
                # fail-closed rollover. No HTTP or quota credit occurs here.
                try:
                    from .quota_daily_archive import archive_closed_day
                    archive_closed_day(self.path, state)
                except OSError:
                    # Reporting must NEVER stop LIVE/provider clients.
                    import logging
                    logging.getLogger(__name__).warning(
                        "API-Football daily quota history could not be saved"
                    )
                # Fail closed after UTC reset: archive confirms the paid plan
                # from real HTTP headers before increasing this allowance.
                state = {'day': day, 'remaining': 7500, 'used': {}}
            try:
                yield state
            finally:
                temporary = Path(str(self.path) + '.tmp')
                with temporary.open('w') as stream:
                    json.dump(state, stream, sort_keys=True)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
                directory = os.open(self.path.parent, os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)

    def charge(self, reserve):
        with self.state() as state:
            hold = state.get('quota_header_hold')
            if isinstance(hold, dict) and hold.get('day') == state['day']:
                raise QuotaPaused('provider_header_anomaly', state['remaining'])
            # Operator configuration is not entitlement. A configured 75k
            # tier needs authenticated /status proof for THIS UTC day before
            # any consumer can debit the shared ledger. Never credit/reset
            # quota here; the existing baseline reconciliation owns that.
            if self.daily_limit == 75000 and (
                state.get('confirmed_api_limit') != 75000
                or state.get('quota_status_baselined_day') != state['day']
            ):
                raise QuotaPaused('provider_tier_unverified', state['remaining'])
            used = state['used'].get(self.consumer, 0)
            if used >= self.limits[self.consumer]:
                raise QuotaPaused('consumer_daily_budget', state['remaining'])
            # Unspent odds allocation is unavailable to every other consumer.
            protected = SAFETY_RESERVE
            # Repairs can use only residual capacity after every live consumer.
            # Other consumers retain A5's existing odds protection unchanged.
            protected_consumers = (
                LIVE_CONSUMERS
                if self.consumer == 'historical_repair'
                else ('odds', 'odds_retry', 'odds_m20')
            )
            for consumer in protected_consumers:
                if consumer != self.consumer:
                    protected += max(0, self.limits.get(consumer, 0) - state['used'].get(consumer, 0))
            # Paid-plan consumers must not exhaust tomorrow's player career
            # backlog or another consumer's guaranteed allowance. This is a
            # share of the *existing* 75k daily pool, not extra entitlement.
            paid_floor = (
                paid_shared_floor(state, exempt=self.consumer)
                if self.daily_limit == 75000 and paid_quota_active(state)
                else None
            )
            if paid_floor is not None:
                if self.consumer == "match_center":
                    # LIVE's own 6.5k limit is checked above. A player
                    # reservation cannot prevent these P0 requests, even
                    # after upstream headers reduce the shared balance.
                    paid_floor = paid_priority_floor(state, "live")
                elif self.consumer == "calendar":
                    # P1 seasonal fixture discovery spends a separate, hard
                    # 1,000/day allocation, ahead of P2 players. Preserve P0
                    # LIVE, all legacy allocations and the 1,000 safety floor.
                    paid_floor = paid_priority_floor(state, "calendar")
                elif self.consumer == "recent":
                    # The daily Kyiv fixture calendar is collected by the
                    # legacy 'recent' client, not the archive's 'calendar'
                    # consumer. Its OWN 400/day cap still applies above.
                    # Do not let P2 player enrichment starve P1 calendar,
                    # but retain LIVE, the separate 1k archive-calendar
                    # allocation, other consumer caps, and safety reserves.
                    paid_floor = paid_shared_floor(
                        state, exempt="recent", protect_players=False,
                        protect_calendar=True,
                    )
                elif self.consumer == "odds":
                    # Product T24's existing 600/day allowance is P1. The
                    # P2 player share can no longer starve it while actual
                    # provider balance still covers LIVE, calendar, other
                    # legacy budgets and the full 1000 safety buffer.
                    # This exception does not apply to odds_retry/M20.
                    paid_floor = paid_priority_floor(state, "odds")
                protected = max(protected, paid_floor)
            if state['remaining'] <= max(reserve, protected):
                raise QuotaPaused('daily_reserve', state['remaining'])
            state['used'][self.consumer] = used + 1
            state['remaining'] -= 1
            return state['day'], state['remaining']

    def observe(self, day, remaining):
        """Never poison the daily ledger with a wildly inconsistent HTTP header.

        A detected anomaly freezes all shared-ledger consumers after the
        current request; a verified /status reconciliation must release it.
        Does not attempt network access while holding the quota file lock.
        """
        with self.state() as state:
            if state['day'] == day and remaining is not None:
                if state.get('quota_header_hold'):
                    return state['remaining']
                current = state['remaining']
                bad_type_or_range = (
                    type(remaining) is not int
                    or remaining < 0
                    or remaining > self.daily_limit
                )
                unexplained_drop = (
                    not bad_type_or_range
                    and current - remaining > 250
                )
                if bad_type_or_range or unexplained_drop:
                    from datetime import datetime, timezone
                    state['quota_header_hold'] = {
                        'day': day,
                        'observed_at_utc': datetime.now(timezone.utc).isoformat(),
                        'local_remaining_after_charge': current,
                        'reported_remaining': (
                            remaining if type(remaining) is int else None
                        ),
                        'reason': (
                            'invalid_header' if bad_type_or_range
                            else 'unexplained_drop_over_250'
                        ),
                    }
                else:
                    state['remaining'] = min(current, remaining)
            return state['remaining']
