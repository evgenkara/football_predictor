"""Shared, paid-only 75k allocation for Magicscore API-Football.

The agreed roadmap is docs/MAGICSCORE_PRODUCT_PLAYER_DATA_LIVE_ROADMAP_20261017.md.
LIVE 6.5k, calendar + match context 1k, legacy research 6.3k, player
enrichment target 56.7k, 1k safety buffer and 3.5k unallocated headroom.
Source /status is mandatory.
This module is pure: both Django archive and non-Django legacy collectors
import it while holding the same locked, atomic DailyQuota JSON ledger.
"""
from datetime import date, datetime, timezone

from data_collector.api_football.archive_policy import BUDGETS

# Enable the paid allocation as soon as /status verifies 75k for the
# current UTC day. Oct 19 was an artificial rollout date; the entitlement
# was already available on Oct 18. Never infer the tier from configuration.
START_DAY = date(2026, 10, 18)
PAID_LIMIT = 75000
MATCH_CENTER = 6500
CALENDAR_TARGET = 1000
PLAYER_TARGET = 56700
BUFFER = 1000
MIN_BUFFER = 1000
UNALLOCATED = 3500

assert sum(BUDGETS.values()) == 6300
assert MATCH_CENTER + CALENDAR_TARGET + sum(BUDGETS.values()) + PLAYER_TARGET + BUFFER + UNALLOCATED == PAID_LIMIT


def active(state, *, now=None):
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(timezone.utc).date().isoformat()
    return (
        day >= START_DAY.isoformat()
        and state.get("day") == day
        and state.get("confirmed_api_limit") == PAID_LIMIT
        and state.get("quota_status_baselined_day") == day
    )


def share_floor(state, *, exempt=None, protect_players=True,
                protect_calendar=True, safety_buffer=BUFFER):
    """Protected unspent balances; use under an exclusive shared ledger lock.

    'exempt' is only a legacy consumer spending its own hard-capped share.
    Player/calendar archive calls exempt their OWN reservations; no other
    consumer may consume them. Every reservation shrinks as actually spent.
    """
    if safety_buffer not in (BUFFER, MIN_BUFFER):
        raise ValueError("Invalid safety buffer")
    used = state.get("used") or {}
    parts = {**BUDGETS, "match_center": MATCH_CENTER}
    floor = safety_buffer + sum(
        max(0, n - used.get(name, 0))
        for name, n in parts.items() if name != exempt
    )
    if protect_players:
        floor += max(0, PLAYER_TARGET - used.get("player_career", 0))
    if protect_calendar:
        floor += max(0, CALENDAR_TARGET - used.get("calendar", 0))
    return floor


def priority_floor(state, lane):
    """Protect fixed product budgets by value: P0 LIVE, P1 calendar, P2 player.

    LIVE may preempt unspent player reservation, but not calendar, legacy
    allowances or safety. Calendar may also preempt unspent player reserve,
    but protects LIVE. Player preserves all other product commitments.
    Separate atomic debit checks enforce each hard lane cap.
    """
    if lane == "live":
        return share_floor(state, exempt="match_center", protect_players=False)
    if lane == "calendar":
        return share_floor(state, protect_calendar=False, protect_players=False)
    if lane == "odds":
        # A paid T24 product capture spends its OWN 600/day share and may
        # preempt unspent P2 player work, but NEVER the P0 LIVE allocation,
        # P1 calendar, other legacy/odds pools, or the full 1k safety buffer.
        # This is not a new entitlement or a quota top-up.
        return share_floor(state, exempt="odds", protect_players=False)
    if lane == "player":
        return share_floor(state, protect_players=False)
    raise ValueError("Unknown paid-plan priority lane")


def _ident(value):
    if type(value) is int and value > 0:
        return str(value)
    if type(value) is str and value.isdecimal() and int(value) > 0:
        return str(int(value))
    return None


def _season(value, year):
    return type(value) is int and 1900 <= value <= year


def classify_task(task, *, year=None):
    """Only source-native exact IDs; never infer ownership by player name.

    Returns 'player', 'calendar' or 'other'. The classifier controls BOTH
    queue selection and which daily share a real provider debit can use.
    """
    if getattr(task.provider, "slug", None) != "api_football":
        return "other"
    params = task.params
    if not isinstance(params, dict):
        return "other"
    kind = task.resource_kind
    rid = _ident(task.resource_id)
    ep = task.endpoint
    year = year or datetime.now(timezone.utc).year

    if kind == "player_season" and ep == "/players" and rid:
        if (_ident(params.get("id")) == rid
                and _season(params.get("season"), year)):
            return "player"
    if (kind == "player_team_classification" and ep == "/teams"
            and rid and _ident(params.get("id")) == rid):
        return "player"
    if kind == "player" and rid and ep in (
        "/players/profiles", "/players/teams", "/players/seasons",
        "/transfers", "/injuries", "/sidelined", "/trophies",
    ):
        if _ident(params.get("player")) == rid:
            return "player"
    if kind == "team" and rid and ep in (
        "/players/squads", "/transfers", "/injuries",
    ) and _ident(params.get("team")) == rid:
        return "player"
    if (kind in ("team_season", "league_season")
            and ep in ("/players", "/players/topscorers",
                       "/players/topassists", "/players/topyellowcards",
                       "/players/topredcards")
            and rid and _season(params.get("season"), year)
            and any(_ident(params.get(k)) == rid for k in ("team", "league"))):
        return "player"

    # Per-fixture detail requires a verified current match link in the
    # Django archive debit; source ID equality here is necessary, not enough.
    if kind in ("fixture", "event") and ep in (
        "/fixtures/events", "/fixtures/lineups",
        "/fixtures/statistics", "/fixtures/players", "/injuries",
    ) and rid and _ident(params.get("fixture")) == rid:
        return "calendar"

    # Calendar / match-context requests must carry exact date or source
    # league/team ids. Legacy LIVE task spending stays separately protected.
    if kind == "date" and ep == "/fixtures":
        d = params.get("date")
        if type(d) is str and d == task.resource_id:
            try:
                date.fromisoformat(d)
                return "calendar"
            except ValueError:
                return "other"
    if kind in ("league_season", "team_season") and ep in (
        "/standings", "/fixtures", "/fixtures/rounds", "/teams",
        "/teams/statistics",
    ):
        if rid and any(_ident(params.get(k)) == rid for k in ("league", "team")):
            return "calendar"
    if kind == "team" and ep in ("/teams", "/teams/seasons") and rid:
        if _ident(params.get("id", params.get("team"))) == rid:
            return "calendar"
    return "other"
