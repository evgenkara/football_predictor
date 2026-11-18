"""Read-only editorial selection and Russian factual scripts for active Django models."""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
import math
import os

from django.db.models import Q
from django.utils import timezone

from football.editorial_tournaments import (
    PRIORITY, approved_tournaments, parse_explicit_ids,
)
from football.editorial_video import VideoScene, VideoStory
from football.models import Match, Tournament
from predictions.models import MagicscorePredictionSnapshot


FINISHED = {"ft", "finished", "aet", "pen"}
UPCOMING = {"ns", "not_started", "scheduled"}
SLOTS = (
    ("youtube", "morning", "result"),
    ("facebook", "morning", "result"),
    ("instagram", "morning", "form"),
    ("youtube", "afternoon", "prediction"),
    ("facebook", "afternoon", "form"),
    ("instagram", "afternoon", "prediction"),
    ("youtube", "evening", "form"),
    ("facebook", "evening", "prediction"),
    ("instagram", "evening", "result"),
)


def _status(status):
    return str(status or "").strip().casefold().replace(" ", "_")


def _percent(number):
    return int((Decimal(str(number)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _score_prose(match):
    if match.home_score > match.away_score:
        return f"Победа {match.home_team.name}"
    if match.away_score > match.home_score:
        return f"Победа {match.away_team.name}"
    return "Ничья"


def _valid_prediction(snapshot, match, now):
    if (
        snapshot.match_id != match.pk
        or snapshot.kickoff != match.start_timestamp
        or not snapshot.generated_at < match.start_timestamp
        or not snapshot.data_cutoff < match.start_timestamp
        or not snapshot.artifact_fit_cutoff < match.start_timestamp
        or snapshot.generated_at > now
    ):
        return False
    values = (snapshot.p_home, snapshot.p_draw, snapshot.p_away)
    return all(math.isfinite(x) and 0 <= x <= 1 for x in values) and math.isclose(
        sum(values), 1.0, rel_tol=0, abs_tol=1e-6
    )


def _prediction_snapshot_map(matches, now):
    matches_by_id = {match.pk: match for match in matches}
    if not matches_by_id:
        return {}
    rows = (
        MagicscorePredictionSnapshot.objects.filter(
            match_id__in=matches_by_id, snapshot_label="PROSPECTIVE",
            generated_at__lte=now,
        )
        .only(
            "id", "match_id", "snapshot_label", "kickoff", "generated_at",
            "data_cutoff", "artifact_fit_cutoff",
            "model_version", "p_home", "p_draw", "p_away",
        )
        .order_by("-generated_at", "-pk")[:800]
    )
    selected = {}
    for row in rows:
        if row.match_id not in selected and _valid_prediction(
            row, matches_by_id[row.match_id], now
        ):
            selected[row.match_id] = row
    return selected


def _recent_form(team_id, before):
    matches = (
        Match.objects.filter(
            start_timestamp__lt=before, home_score__isnull=False,
            away_score__isnull=False,
        )
        .filter(Q(home_team_id=team_id) | Q(away_team_id=team_id))
        .order_by("-start_timestamp", "-pk")[:16]
    )
    selected = []
    for match in matches:
        if _status(match.status) not in FINISHED:
            continue
        home = match.home_team_id == team_id
        goals = match.home_score if home else match.away_score
        conceded = match.away_score if home else match.home_score
        selected.append((goals, conceded, 3 if goals > conceded else 1 if goals == conceded else 0))
        if len(selected) == 5:
            break
    if len(selected) < 3:
        return None
    n = len(selected)
    return {
        "count": n,
        "points_per_match": round(sum(row[2] for row in selected) / n, 2),
        "goals_per_match": round(sum(row[0] for row in selected) / n, 2),
        "conceded_per_match": round(sum(row[1] for row in selected) / n, 2),
        "wins": sum(row[2] == 3 for row in selected),
    }


def _base_scenes(match, title):
    return [VideoScene(
        eyebrow=title,
        headline=f"{match.home_team.name}\n—\n{match.away_team.name}",
        detail=match.tournament.name,
        speech=f"{match.home_team.name} против {match.away_team.name}.",
    )]


def _cta():
    return VideoScene(
        eyebrow="MAGICSCORE",
        headline="Футбол\nв цифрах",
        detail="Подробная статистика — на Magicscore.pro",
        speech="Ещё больше футбольной аналитики на Магикскор.",
    )


def _snapshot_info(snapshot):
    return {
        "model_version": snapshot.model_version,
        "snapshot_id": snapshot.pk,
        "generated_at": snapshot.generated_at.isoformat(),
        "data_cutoff": snapshot.data_cutoff.isoformat(),
        "p_home": snapshot.p_home,
        "p_draw": snapshot.p_draw,
        "p_away": snapshot.p_away,
    }


def _story(match, topic, platform, slot, *, snapshot=None, form=None):
    scenes = _base_scenes(match, {
        "result": "ПОСЛЕ МАТЧА", "prediction": "ПРОГНОЗ ДНЯ", "form": "СРАВНЕНИЕ ФОРМЫ"
    }[topic])
    provenance = {
        "match_id": match.pk,
        "home_team_id": match.home_team_id,
        "away_team_id": match.away_team_id,
        "tournament_id": match.tournament_id,
        "kickoff": match.start_timestamp.isoformat(),
        "source": "football.Match",
    }
    if topic == "result":
        score = f"{match.home_score}:{match.away_score}"
        total = match.home_score + match.away_score
        scenes.extend((
            VideoScene(
                "ФИНАЛЬНЫЙ СЧЁТ", score, _score_prose(match),
                f"Матч завершился со счётом {match.home_score} — {match.away_score}.",
            ),
            VideoScene(
                "ГОЛЫ В МАТЧЕ", str(total),
                "Всего забито голов",
                f"За игру команды забили {total} голов.",
            ),
        ))
        provenance["result"] = {"home": match.home_score, "away": match.away_score}
        if snapshot:
            provenance["prediction"] = _snapshot_info(snapshot)
    elif topic == "prediction":
        if snapshot is None:
            raise ValueError("A pre-match video needs a valid frozen probability snapshot.")
        homes = (_percent(snapshot.p_home), _percent(snapshot.p_draw), _percent(snapshot.p_away))
        labels = (f"Победа {match.home_team.name}", "Ничья", f"Победа {match.away_team.name}")
        best = max(range(3), key=lambda i: (homes[i], -i))
        scenes.extend((
            VideoScene(
                "ВЕРОЯТНОСТИ 1X2",
                f"{homes[0]}%   {homes[1]}%   {homes[2]}%",
                "Победа хозяев · ничья · победа гостей",
                f"Модель оценивает победу хозяев в {homes[0]} процентов, ничью в {homes[1]} процентов, победу гостей в {homes[2]} процентов.",
            ),
            VideoScene(
                "ГЛАВНЫЙ СИГНАЛ", f"{homes[best]}%", labels[best],
                f"Самая высокая вероятность у исхода: {labels[best]}, {homes[best]} процентов.",
                probability=(snapshot.p_home, snapshot.p_draw, snapshot.p_away)[best],
            ),
        ))
        provenance["prediction"] = _snapshot_info(snapshot)
    else:
        if not form:
            raise ValueError("A form comparison needs completed source matches.")
        home, away = form
        scenes.extend((
            VideoScene(
                "ПОСЛЕДНИЕ МАТЧИ",
                f"{home['count']} и {away['count']}",
                "Проверенные завершённые игры",
                f"Сравниваем последние {home['count']} матчей хозяев и {away['count']} матчей гостей.",
            ),
            VideoScene(
                "ОЧКИ ЗА ИГРУ",
                f"{home['points_per_match']:g} : {away['points_per_match']:g}",
                "Слева хозяева, справа гости",
                f"Очки в среднем за матч: {home['points_per_match']:g} против {away['points_per_match']:g}.",
            ),
        ))
        provenance["form"] = {"home": home, "away": away}
    scenes.append(_cta())
    return VideoStory(
        platform=platform, slot=slot, topic=topic,
        match_id=match.pk, tournament_id=match.tournament_id,
        tournament=match.tournament.name,
        home_team=match.home_team.name, away_team=match.away_team.name,
        kickoff_utc=match.start_timestamp.isoformat(),
        provenance=provenance, scenes=tuple(scenes),
    )


def plan_native_videos(*, now=None, hours=72, limit=9, match_id=None):
    """Select up to nine independent editorial artifacts; read-only, zero HTTP."""
    if not 1 <= limit <= 9 or not 1 <= hours <= 168:
        raise ValueError("Maximum nine videos and 168-hour horizon.")
    now = now or timezone.now()
    extra = parse_explicit_ids(os.environ.get("MAGICSCORE_EDITORIAL_TOURNAMENT_IDS", ""))
    allowed = approved_tournaments(
        Tournament.objects.only("id", "name", "country_code"), extra
    )
    if not allowed:
        return ()
    matches = list(
        Match.objects.filter(
            tournament_id__in=allowed,
            start_timestamp__gte=now - timedelta(hours=36),
            start_timestamp__lte=now + timedelta(hours=hours),
        )
        .select_related("home_team", "away_team", "tournament")
        .order_by("start_timestamp", "pk")[:400]
    )
    if match_id is not None:
        matches = [m for m in matches if m.pk == match_id]
    snapshots = _prediction_snapshot_map(matches, now)
    groups = defaultdict(list)
    for match in matches:
        status = _status(match.status)
        if status in FINISHED and match.home_score is not None and match.away_score is not None and match.start_timestamp < now:
            groups["result"].append(match)
        if status in UPCOMING and match.start_timestamp >= now + timedelta(hours=2) and match.pk in snapshots:
            groups["prediction"].append(match)
        if status in UPCOMING and match.start_timestamp >= now + timedelta(hours=2):
            groups["form"].append(match)
    for topic, candidates in groups.items():
        candidates.sort(key=lambda m: (
            -PRIORITY[allowed[m.tournament_id]],
            abs((now - m.start_timestamp).total_seconds()),
            m.pk,
        ))
    form_cache = {}
    stories, used_global, used_platform = [], set(), defaultdict(set)
    for platform, slot, primary_topic in SLOTS:
        if len(stories) >= limit:
            break
        # Distinct videos by default, platform-local repeats always forbidden.
        chosen = None
        for allow_reuse in (False, True):
            if chosen:
                break
            for topic in (primary_topic, "prediction", "result", "form"):
                for match in groups.get(topic, ()):
                    identity = (match.pk, topic)
                    if match.pk in used_platform[platform] or (not allow_reuse and identity in used_global):
                        continue
                    form = None
                    if topic == "form":
                        key = (match.pk, match.start_timestamp)
                        if key not in form_cache:
                            form_cache[key] = (
                                _recent_form(match.home_team_id, match.start_timestamp),
                                _recent_form(match.away_team_id, match.start_timestamp),
                            )
                        form = form_cache[key]
                        if not all(form):
                            continue
                    chosen = _story(
                        match, topic, platform, slot,
                        snapshot=snapshots.get(match.pk), form=form,
                    )
                    break
                if chosen:
                    break
        if chosen is not None:
            used_global.add((chosen.match_id, chosen.topic))
            used_platform[platform].add(chosen.match_id)
            stories.append(chosen)
    return tuple(stories)
