"""Safely recover stale LIVE scoreboard from independent saved provider RAW.

No HTTP. No fuzzy identities. No terminal status changes. API-Football
remains preferred whenever its fixture observation is at least as fresh.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from typing import NamedTuple

from django.db import transaction
from django.utils import timezone

from football.models import Match, RawMatchData
from provider_data.adapters.promiedos import iter_games
from provider_data.models import ProviderMatchLink, ProviderRawSnapshot


PROVIDERS = ("promiedos", "pfl_official", "bsd_football")
PFL_ENDPOINTS = frozenset({
    "/calendar-json/1", "/calendar-json/2a", "/calendar-json/2b",
})


class SourceScore(NamedTuple):
    provider: str
    external_id: str
    home: int
    away: int
    snapshot_id: int
    fetched_at: object


@dataclass(frozen=True)
class ScoreDecision:
    match_id: int
    status: str
    score: tuple[int, int] | None = None
    provider: str | None = None
    snapshot_id: int | None = None


def _score(home, away):
    """Two complete nonnegative integer goals, never guessed from strings."""
    if any(type(x) is bool for x in (home, away)):
        return None
    try:
        if home is None or away is None:
            return None
        if isinstance(home, float) or isinstance(away, float):
            return None
        h, a = int(home), int(away)
    except (TypeError, ValueError, OverflowError):
        return None
    if min(h, a) < 0 or max(h, a) > 99:
        return None
    return h, a


def extract_scores(provider, payload):
    """Return provider-native event ID -> current score; reject duplicate IDs."""
    found = {}
    duplicates = set()
    if provider == "promiedos":
        for _league, game in iter_games(payload):
            external_id = str(game.get("id") or "")
            state = game.get("status")
            if not external_id or not isinstance(state, dict) or state.get("enum") == 3:
                continue
            scores = game.get("scores")
            if not isinstance(scores, list) or len(scores) != 2:
                continue
            score = _score(*scores)
            if score is None:
                continue
            if external_id in found:
                duplicates.add(external_id)
            found[external_id] = score
    elif provider == "bsd_football":
        # BSD /events/live/ emits regulation-time scores. Do not add
        # extra-time or penalties to these fields without an explicit contract.
        rows = payload if isinstance(payload, list) else (
            payload.get("results", payload.get("events", []))
            if isinstance(payload, dict) else []
        )
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            external_id = str(row.get("id") or "")
            status = str(row.get("status") or "").lower()
            if not external_id or status not in (
                "live", "inprogress", "in_progress", "halftime"
            ):
                continue
            score = _score(row.get("home_score"), row.get("away_score"))
            if score is None:
                continue
            if external_id in found:
                duplicates.add(external_id)
            found[external_id] = score
    elif provider == "pfl_official":
        for tour in (payload.get("tours", []) if isinstance(payload, dict) else []):
            if not isinstance(tour, dict):
                continue
            for game in tour.get("matches") or []:
                if not isinstance(game, dict):
                    continue
                external_id = str(game.get("matchId") or "")
                score_data = game.get("score")
                if not external_id or not isinstance(score_data, dict):
                    continue
                if score_data.get("finished") is True:
                    continue
                score = _score(score_data.get("home"), score_data.get("away"))
                if score is None:
                    continue
                if external_id in found:
                    duplicates.add(external_id)
                found[external_id] = score
    for external_id in duplicates:
        del found[external_id]
    return found


def recent_scores(now, *, max_age_minutes=12):
    """Only recent immutable snapshots, never disabled or invalid providers."""
    cutoff = now - timedelta(minutes=max_age_minutes)
    query = (
        ProviderRawSnapshot.objects
        .filter(
            provider__slug__in=PROVIDERS,
            provider__is_enabled=True,
            fetched_at__gte=cutoff,
            fetched_at__lte=now,
            capability="fixtures",
            semantic_status="success",
        )
        .select_related("provider")
        .order_by("-fetched_at", "-pk")
    )
    seen = set()
    result = []
    for snapshot in query[:60]:
        slug = snapshot.provider.slug
        key = (slug, snapshot.request_key)
        if key in seen:
            continue
        seen.add(key)
        if slug == "promiedos" and not snapshot.request_key.startswith("games:"):
            continue
        if slug == "pfl_official" and snapshot.endpoint not in PFL_ENDPOINTS:
            continue
        if slug == "bsd_football" and snapshot.endpoint != "/events/live/":
            continue
        for external_id, score in extract_scores(slug, snapshot.payload).items():
            result.append(SourceScore(
                slug, external_id, *score, snapshot.pk, snapshot.fetched_at,
            ))
    return result


def _api_fixture_time(match_id):
    return (
        RawMatchData.objects
        .filter(match_id=match_id, provider="api_football", data_type="fixture")
        .values_list("fetched_at", flat=True)
        .first()
    )


def evaluate_live_scores(now=None, *, max_age_minutes=12):
    """Choose a single verified, nonconflicting fresher provider per match."""
    now = now or timezone.now()
    candidates = recent_scores(now, max_age_minutes=max_age_minutes)
    if not candidates:
        return []
    by_external = defaultdict(list)
    for item in candidates:
        by_external[(item.provider, item.external_id)].append(item)

    links = ProviderMatchLink.objects.filter(
        provider__slug__in=PROVIDERS,
        is_safe=True,
        is_verified=True,
        match__status__iexact="live",
        match__start_timestamp__lte=now,
        match__start_timestamp__gte=now - timedelta(hours=5),
    ).select_related("provider", "match")

    matched = defaultdict(list)
    match_map = {}
    for link in links:
        if (
            link.source_kickoff is None
            or abs((link.source_kickoff - link.match.start_timestamp).total_seconds()) > 300
        ):
            continue
        match_map[link.match_id] = link.match
        for item in by_external.get((link.provider.slug, link.external_match_id), ()):
            matched[link.match_id].append(item)

    decisions = []
    for match_id in sorted(matched):
        match = match_map[match_id]
        items = matched[match_id]
        scores = {(x.home, x.away) for x in items}
        if len(scores) != 1:
            decisions.append(ScoreDecision(match_id, "SOURCE_CONFLICT"))
            continue
        item = max(items, key=lambda x: (x.fetched_at, x.snapshot_id))
        if (match.home_score is not None and item.home < match.home_score
                or match.away_score is not None and item.away < match.away_score):
            decisions.append(ScoreDecision(match_id, "SCORE_REGRESSION"))
            continue
        if (match.home_score, match.away_score) == (item.home, item.away):
            decisions.append(ScoreDecision(match_id, "UNCHANGED"))
            continue
        api_time = _api_fixture_time(match_id)
        if api_time and api_time >= item.fetched_at:
            decisions.append(ScoreDecision(match_id, "API_NEWER"))
            continue
        decisions.append(ScoreDecision(
            match_id, "ELIGIBLE", (item.home, item.away),
            item.provider, item.snapshot_id,
        ))
    return decisions


def apply_live_scores(decisions, *, now=None):
    """Atomic materialization; source and canonical guards are rechecked."""
    now = now or timezone.now()
    changed = 0
    for decision in decisions:
        if decision.status != "ELIGIBLE" or decision.score is None:
            continue
        with transaction.atomic():
            match = Match.objects.select_for_update().filter(pk=decision.match_id).first()
            snapshot = ProviderRawSnapshot.objects.filter(
                pk=decision.snapshot_id,
                provider__slug=decision.provider,
            ).first()
            if match is None or snapshot is None:
                continue
            link = ProviderMatchLink.objects.filter(
                provider__slug=decision.provider,
                provider__is_enabled=True,
                match=match,
                is_safe=True,
                is_verified=True,
            ).first()
            if (
                link is None
                or link.source_kickoff is None
                or abs((link.source_kickoff - match.start_timestamp).total_seconds()) > 300
                or (match.status or "").lower() != "live"
                or not now - timedelta(hours=5) <= match.start_timestamp <= now
                or snapshot.fetched_at > now
                or snapshot.fetched_at < now - timedelta(minutes=12)
                or snapshot.capability != "fixtures"
                or snapshot.semantic_status != "success"
                or (match.home_score is not None and match.home_score > decision.score[0])
                or (match.away_score is not None and match.away_score > decision.score[1])
            ):
                continue
            api_time = _api_fixture_time(match.pk)
            if api_time is not None and api_time >= snapshot.fetched_at:
                continue
            source = extract_scores(decision.provider, snapshot.payload).get(
                link.external_match_id
            )
            if source != decision.score:
                continue
            if (match.home_score, match.away_score) == decision.score:
                continue
            match.home_score, match.away_score = decision.score
            raw = dict(match.raw_data) if isinstance(match.raw_data, dict) else {}
            raw["provider_live_score"] = {
                "provider": decision.provider,
                "snapshot_id": decision.snapshot_id,
                "fetched_at": snapshot.fetched_at.isoformat(),
                "score": list(decision.score),
            }
            match.raw_data = raw
            match.save(update_fields=[
                "home_score", "away_score", "raw_data", "updated_at",
            ])
            changed += 1
    return changed
