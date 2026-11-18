"""Read-only Stage 1D storyboard selection on the LIVE Magicscore Django schema.

Bounded local PostgreSQL reads only. NO collector, provider HTTP, model training,
Render/ContentItem migrations or publication side effects.
"""

from datetime import timedelta
import os
from math import isfinite

from django.db.models import Q
from django.utils import timezone

from football.models import Match, Tournament
from football.stage1d_scenarios import (
    FixtureFacts, Frozen1X2, LastMatches, build_final_whistle,
    build_match_day, build_team_battle,
)
from football.stage1d_tournaments import PRIORITY, approved_tournaments, parse_explicit_ids
from predictions.models import MagicscorePredictionSnapshot


UPCOMING_CODES = frozenset({
    "ns", "not_started", "not started", "scheduled", "tbd", "notstarted",
})
FINISHED_CODES = frozenset({
    "ft", "finished", "full time", "full_time", "match finished",
    "aet", "after extra time", "pen", "after penalties",
})
MAX_MATCH_CANDIDATES = 350
MAX_SNAPSHOTS = 800
MAX_FORM_LOOKBACK = 20


def _normalized_status(status):
    return " ".join(str(status or "").casefold().strip().split())


def _facts(match, status):
    return FixtureFacts(
        match_id=match.pk, tournament_id=match.tournament_id,
        tournament_name=match.tournament.name,
        home_team_id=match.home_team_id, away_team_id=match.away_team_id,
        home_team=match.home_team.name, away_team=match.away_team.name,
        kickoff=match.start_timestamp, status=status,
        home_score=match.home_score, away_score=match.away_score,
    )


def _valid_frozen(row, match, now):
    times = (row.generated_at, row.data_cutoff, row.artifact_fit_cutoff)
    if (
        row.match_id != match.pk or row.kickoff != match.start_timestamp or
        not all(t is not None and timezone.is_aware(t) and t < match.start_timestamp for t in times) or
        row.generated_at > now or
        not all(isinstance(p, (int, float)) and isfinite(p) and 0 <= p <= 1
                for p in (row.p_home, row.p_draw, row.p_away)) or
        abs(row.p_home + row.p_draw + row.p_away - 1) > 1e-6
    ):
        return False
    return bool(row.model_version and row.snapshot_label == "PROSPECTIVE")


def _frozen_snapshots(matches, now):
    by_id = {m.pk: m for m in matches}
    if not by_id:
        return {}
    rows = MagicscorePredictionSnapshot.objects.filter(
        match_id__in=tuple(by_id), snapshot_label="PROSPECTIVE",
        generated_at__lte=now,
    ).only(
        "pk", "match_id", "model_version", "snapshot_label", "kickoff",
        "generated_at", "data_cutoff", "artifact_fit_cutoff",
        "p_home", "p_draw", "p_away",
    ).order_by("-generated_at", "-pk")[:MAX_SNAPSHOTS]
    result = {}
    for row in rows:
        if row.match_id in result or not _valid_frozen(row, by_id[row.match_id], now):
            continue
        result[row.match_id] = Frozen1X2(
            snapshot_id=row.pk, model_version=row.model_version,
            generated_at=row.generated_at, data_cutoff=row.data_cutoff,
            fit_cutoff=row.artifact_fit_cutoff, kickoff=row.kickoff,
            p_home=row.p_home, p_draw=row.p_draw, p_away=row.p_away,
        )
    return result


def _recent_form(team_id, *, before):
    """Last 3–5 verified full-time matches BEFORE current fixture/selection time."""
    query = (
        Match.objects.filter(
            start_timestamp__lt=before,
            home_score__isnull=False,
            away_score__isnull=False,
        )
        .filter(Q(home_team_id=team_id) | Q(away_team_id=team_id))
        .order_by("-start_timestamp", "-pk")[:MAX_FORM_LOOKBACK]
    )
    ids, points, scored, conceded = [], 0, 0, 0
    for row in query:
        if _normalized_status(row.status) not in FINISHED_CODES:
            continue
        is_home = row.home_team_id == team_id
        gf = row.home_score if is_home else row.away_score
        ga = row.away_score if is_home else row.home_score
        if gf is None or ga is None or gf < 0 or ga < 0:
            continue
        ids.append(row.pk)
        points += 3 if gf > ga else 1 if gf == ga else 0
        scored += gf
        conceded += ga
        if len(ids) == 5:
            break
    if len(ids) < 3:
        return None
    return LastMatches(team_id=team_id, source_match_ids=tuple(ids),
                       points=points, goals_for=scored, goals_against=conceded)


def shortlist_stage1d_stories(*, now=None, hours=72, limit_per_type=1, only_match_id=None):
    """Return independently eligible factual stories; output never creates a DB row."""
    if not isinstance(hours, int) or not 1 <= hours <= 168:
        raise ValueError("--hours must be between 1 and 168.")
    if not isinstance(limit_per_type, int) or not 1 <= limit_per_type <= 3:
        raise ValueError("Each format can create 1..3 preview stories.")
    now = now or timezone.now()
    if timezone.is_naive(now):
        raise ValueError("Story selection requires timezone-aware now.")
    if only_match_id is not None and (
        not isinstance(only_match_id, int) or only_match_id <= 0
    ):
        raise ValueError("--match-id must be a positive integer.")

    overrides = parse_explicit_ids(os.getenv("MAGICSCORE_EDITORIAL_TOURNAMENT_IDS", ""))
    approved = approved_tournaments(
        Tournament.objects.only("pk", "name", "country_code"), overrides
    )
    if not approved:
        return ()
    qs = Match.objects.filter(
        tournament_id__in=approved,
        start_timestamp__gte=now - timedelta(hours=36),
        start_timestamp__lte=now + timedelta(hours=hours),
    ).select_related("home_team", "away_team", "tournament")
    if only_match_id:
        qs = qs.filter(pk=only_match_id)
    matches = list(qs.order_by("start_timestamp", "pk")[:MAX_MATCH_CANDIDATES])
    # Rank on approved priority, not raw database insertion order.
    matches.sort(key=lambda m: (
        -PRIORITY[approved[m.tournament_id]],
        abs((m.start_timestamp - now).total_seconds()), m.pk,
    ))
    snapshots = _frozen_snapshots(matches, now)
    form_cache = {}
    stories, used, count = [], set(), {
        "match_day": 0, "team_battle": 0, "final_whistle": 0,
    }
    for content_type in ("match_day", "team_battle", "final_whistle"):
        for match in matches:
            if count[content_type] >= limit_per_type:
                break
            if match.pk in used:
                continue
            status = _normalized_status(match.status)
            is_future = status in UPCOMING_CODES and match.start_timestamp >= now + timedelta(hours=2)
            is_finished = (
                status in FINISHED_CODES and match.start_timestamp <= now and
                match.home_score is not None and match.away_score is not None
            )
            if not is_future and not is_finished:
                continue
            try:
                if content_type == "match_day":
                    if not is_future or match.pk not in snapshots:
                        continue
                    story = build_match_day(
                        _facts(match, "upcoming"), snapshots[match.pk],
                    )
                elif content_type == "team_battle":
                    if not is_future:
                        continue
                    form = []
                    for team_id in (match.home_team_id, match.away_team_id):
                        key = (team_id, min(now, match.start_timestamp))
                        if key not in form_cache:
                            form_cache[key] = _recent_form(team_id, before=key[1])
                        form.append(form_cache[key])
                    if not all(form):
                        continue
                    story = build_team_battle(_facts(match, "upcoming"), form[0], form[1])
                else:
                    if not is_finished:
                        continue
                    story = build_final_whistle(
                        _facts(match, "finished"), frozen=snapshots.get(match.pk)
                    )
            except (ValueError, AttributeError, TypeError):
                # Broken source row: skip without fabricating a readable storyboard.
                continue
            stories.append(story)
            used.add(match.pk)
            count[content_type] += 1
    return tuple(stories)
