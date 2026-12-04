"""Three factual editorial scripts for the ORIGINAL September Stage 1D visual template.

This module does NOT render video, change layouts, use network or write a DB.
A scene manifest is a handoff to the recovered Stage 1D renderer, not a
replacement drawing engine. Facts carry their canonical source identities.
"""

from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal, ROUND_FLOOR
from math import isfinite
from typing import Optional
from zoneinfo import ZoneInfo


TEMPLATE_ID = "magicscore-stage1d-living-hold"
SCHEMA_VERSION = "stage1d-scripts.v1"
MATCH_DAY = "match_day"
TEAM_BATTLE = "team_battle"
FINAL_WHISTLE = "final_whistle"
ALLOWED_FORMATS = (MATCH_DAY, TEAM_BATTLE, FINAL_WHISTLE)
LABELS = {
    MATCH_DAY: "Матч дня",
    TEAM_BATTLE: "Битва команд",
    FINAL_WHISTLE: "После финального свистка",
}
# Editorial timings, NOT a directive to stretch the accepted Stage 1D motion.
TARGET_SECONDS = {MATCH_DAY: 25, TEAM_BATTLE: 26, FINAL_WHISTLE: 24}


def _aware(value, label):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f"{label} must be a timezone-aware datetime.")


def _safe_text(value, label, max_length=90):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= max_length:
        raise ValueError(f"{label} is missing or too long.")
    if any(ord(c) < 32 for c in value) or any(c in value for c in "<>{}"):
        raise ValueError(f"{label} contains unsafe characters.")
    return value.strip()


def _positive_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive canonical integer.")


@dataclass(frozen=True)
class FixtureFacts:
    match_id: int
    tournament_id: int
    tournament_name: str
    home_team_id: int
    away_team_id: int
    home_team: str
    away_team: str
    kickoff: datetime
    status: str
    home_score: Optional[int] = None
    away_score: Optional[int] = None

    def __post_init__(self):
        for name in ("match_id", "tournament_id", "home_team_id", "away_team_id"):
            _positive_int(getattr(self, name), name)
        if self.home_team_id == self.away_team_id:
            raise ValueError("The fixture teams must differ.")
        for name in ("tournament_name", "home_team", "away_team", "status"):
            _safe_text(getattr(self, name), name)
        _aware(self.kickoff, "kickoff")
        for score in (self.home_score, self.away_score):
            if score is not None and (
                isinstance(score, bool) or not isinstance(score, int) or not 0 <= score <= 50
            ):
                raise ValueError("Scores must be bounded nonnegative integers.")


@dataclass(frozen=True)
class Frozen1X2:
    snapshot_id: int
    model_version: str
    generated_at: datetime
    data_cutoff: datetime
    fit_cutoff: datetime
    kickoff: datetime
    p_home: float
    p_draw: float
    p_away: float

    def __post_init__(self):
        _positive_int(self.snapshot_id, "snapshot_id")
        _safe_text(self.model_version, "model_version")
        for field in ("generated_at", "data_cutoff", "fit_cutoff", "kickoff"):
            _aware(getattr(self, field), field)
        if not all(
            getattr(self, field) < self.kickoff
            for field in ("generated_at", "data_cutoff", "fit_cutoff")
        ):
            raise ValueError("Prediction provenance violates pre-kickoff causality.")
        ps = (self.p_home, self.p_draw, self.p_away)
        if not all(isinstance(v, (float, int)) and not isinstance(v, bool) and
                   isfinite(v) and 0 <= v <= 1 for v in ps):
            raise ValueError("The frozen probabilities must be in [0, 1].")
        if abs(sum(ps) - 1) > 1e-6:
            raise ValueError("Frozen 1X2 probabilities must sum to 1.")


@dataclass(frozen=True)
class LastMatches:
    team_id: int
    source_match_ids: tuple[int, ...]
    points: int
    goals_for: int
    goals_against: int

    def __post_init__(self):
        _positive_int(self.team_id, "team_id")
        ids = self.source_match_ids
        if not 3 <= len(ids) <= 5 or len(set(ids)) != len(ids):
            raise ValueError("Form needs 3–5 unique completed matches.")
        for key in ids:
            _positive_int(key, "form match_id")
        for name in ("points", "goals_for", "goals_against"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError("Form aggregates must be nonnegative integers.")
        if self.points > 3 * len(ids):
            raise ValueError("Form points exceed the maximum.")

    @property
    def sample(self):
        return len(self.source_match_ids)

    @property
    def points_per_match(self):
        return round(self.points / self.sample, 2)

    @property
    def goals_per_match(self):
        return round(self.goals_for / self.sample, 2)


@dataclass(frozen=True)
class VerifiedMatchStats:
    match_id: int
    stats_row_id: int
    provider: str
    home_shots_on_goal: Optional[int] = None
    away_shots_on_goal: Optional[int] = None
    home_xg: Optional[float] = None
    away_xg: Optional[float] = None

    def __post_init__(self):
        _positive_int(self.match_id, "match_id")
        _positive_int(self.stats_row_id, "stats_row_id")
        _safe_text(self.provider, "provider")
        for field in ("home_shots_on_goal", "away_shots_on_goal"):
            value = getattr(self, field)
            if value is not None and (
                not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 100
            ):
                raise ValueError("Shots on target are invalid.")
        for field in ("home_xg", "away_xg"):
            value = getattr(self, field)
            if value is not None and (
                not isinstance(value, (float, int)) or not isfinite(value) or not 0 <= value <= 15
            ):
                raise ValueError("xG figures are invalid.")
        if ((self.home_shots_on_goal is None) != (self.away_shots_on_goal is None) or
            (self.home_xg is None) != (self.away_xg is None)):
            raise ValueError("Incomplete statistical pairs must not be narrated.")
        if self.home_shots_on_goal is None and self.home_xg is None:
            raise ValueError("No complete shots or xG pair.")


@dataclass(frozen=True)
class StoryScene:
    key: str
    heading: str
    screen: str
    narration: str
    duration_seconds: int
    visual_role: str

    def __post_init__(self):
        for key in ("key", "heading", "screen", "narration", "visual_role"):
            _safe_text(getattr(self, key), key, 300)
        if not isinstance(self.duration_seconds, int) or not 2 <= self.duration_seconds <= 8:
            raise ValueError("Scene duration must be 2–8s.")


@dataclass(frozen=True)
class Stage1DStory:
    content_type: str
    fixture: FixtureFacts
    scenes: tuple[StoryScene, ...]
    provenance: dict

    def __post_init__(self):
        if self.content_type not in ALLOWED_FORMATS:
            raise ValueError("Unsupported editorial scenario.")
        if not 4 <= len(self.scenes) <= 7:
            raise ValueError("Editorial video needs 4–7 factual scenes.")
        if len({s.key for s in self.scenes}) != len(self.scenes):
            raise ValueError("Duplicate scene keys.")
        if sum(s.duration_seconds for s in self.scenes) != TARGET_SECONDS[self.content_type]:
            raise ValueError("Duration must match the editorial storyboard.")
        if self.provenance.get("match_id") != self.fixture.match_id:
            raise ValueError("Canonical match provenance mismatch.")

    def manifest(self):
        fixture = asdict(self.fixture)
        fixture["kickoff"] = self.fixture.kickoff.isoformat()
        return {
            "schema_version": SCHEMA_VERSION,
            "visual_template": TEMPLATE_ID,
            "visual_baseline_immutable": True,
            "render_status": "requires_original_stage1d_source",
            "platforms": ["youtube", "facebook", "instagram"],
            "language": "ru",
            "content_type": self.content_type,
            "duration_seconds": TARGET_SECONDS[self.content_type],
            "fixture": fixture,
            "scenes": [asdict(s) for s in self.scenes],
            "provenance": self.provenance,
            "publication_eligible": False,
        }


def _percentages(frozen):
    """Largest remainder: integer on-screen labels sum to exactly 100%."""
    values = [Decimal(str(frozen.p_home)), Decimal(str(frozen.p_draw)), Decimal(str(frozen.p_away))]
    exact = [v * 100 for v in values]
    base = [int(v.to_integral_value(rounding=ROUND_FLOOR)) for v in exact]
    missing = 100 - sum(base)
    order = sorted(range(3), key=lambda index: (-(exact[index] - base[index]), index))
    for index in order[:missing]:
        base[index] += 1
    return tuple(base)


def _fixtures(facts, prefix):
    time = facts.kickoff.astimezone(ZoneInfo("Europe/Kyiv"))
    return (
        StoryScene(
            "hook", LABELS[prefix], f"{facts.home_team} — {facts.away_team}",
            f"{facts.home_team} против {facts.away_team}.", 3, "stage1d_brand",
        ),
        StoryScene(
            "fixture", facts.tournament_name,
            f"{time:%d.%m · %H:%M} Киев",
            f"Турнир {facts.tournament_name}. Начало в {time:%H:%M} по Киеву.",
            4, "stage1d_fixture_flags",
        ),
    )


def _finish(duration):
    return StoryScene(
        "end", "MAGICSCORE", "magicscore.pro",
        "Подробности на Магикскор.", duration, "stage1d_status_footer",
    )


def _form_text(home, away):
    return (
        f"Очки за игру: {home.points_per_match:g} и {away.points_per_match:g}. "
        f"Голы за игру: {home.goals_per_match:g} и {away.goals_per_match:g}."
    )


def build_match_day(facts, frozen, *, home_form=None, away_form=None):
    if facts.status != "upcoming" or frozen.kickoff != facts.kickoff:
        raise ValueError("Match day must be upcoming with its own frozen snapshot.")
    ph, pd, pa = _percentages(frozen)
    probabilities = (frozen.p_home, frozen.p_draw, frozen.p_away)
    winner = max(range(3), key=lambda i: probabilities[i])
    selections = (f"Победа {facts.home_team}", "Ничья", f"Победа {facts.away_team}")
    form_available = (
        home_form is not None and away_form is not None and
        home_form.team_id == facts.home_team_id and away_form.team_id == facts.away_team_id
    )
    if not form_available:
        raise ValueError("Match-day format requires verified form for both teams.")
    form_scene = StoryScene(
        "form", "Последние матчи",
        f"Очки за игру: {home_form.points_per_match:g} / {away_form.points_per_match:g}",
        _form_text(home_form, away_form), 5, "stage1d_comparison",
    )
    scenes = _fixtures(facts, MATCH_DAY) + (
        StoryScene(
            "probabilities", "Вероятности 1X2",
            f"{ph}% · {pd}% · {pa}%",
            f"Шансы исходов по модели: {ph}, {pd} и {pa} процентов.",
            5, "stage1d_three_way_bar",
        ),
        form_scene,
        StoryScene(
            "signal", "Главный сигнал модели",
            f"{selections[winner]} · {_percentages(frozen)[winner]}%",
            f"Наибольшая вероятность у исхода: {selections[winner]}.",
            5, "stage1d_model_signal",
        ),
        _finish(3),
    )
    provenance = {
        "match_id": facts.match_id, "prediction_snapshot_id": frozen.snapshot_id,
        "model_version": frozen.model_version,
        "generated_at": frozen.generated_at.isoformat(),
        "data_cutoff": frozen.data_cutoff.isoformat(),
        "fit_cutoff": frozen.fit_cutoff.isoformat(),
        "probabilities_exact": list(probabilities),
    }
    if form_available:
        provenance["form_match_ids"] = {
            "home": list(home_form.source_match_ids),
            "away": list(away_form.source_match_ids),
        }
    return Stage1DStory(MATCH_DAY, facts, scenes, provenance)


def build_team_battle(facts, home_form, away_form):
    if facts.status != "upcoming" or (
        home_form.team_id != facts.home_team_id or away_form.team_id != facts.away_team_id
    ):
        raise ValueError("Team battle needs correct teams and an upcoming match.")
    scenes = _fixtures(facts, TEAM_BATTLE) + (
        StoryScene(
            "sample", "Последние завершённые игры",
            f"{home_form.sample} против {away_form.sample}",
            f"Сравниваем {home_form.sample} матчей хозяев и {away_form.sample} матчей гостей.",
            5, "stage1d_match_samples",
        ),
        StoryScene(
            "points", "Очки за игру",
            f"{home_form.points_per_match:g} — {away_form.points_per_match:g}",
            f"Средние очки: {home_form.points_per_match:g} против {away_form.points_per_match:g}.",
            5, "stage1d_comparison_bar",
        ),
        StoryScene(
            "goals", "Голы за игру",
            f"{home_form.goals_per_match:g} — {away_form.goals_per_match:g}",
            f"В среднем забивают: {home_form.goals_per_match:g} и {away_form.goals_per_match:g}.",
            5, "stage1d_comparison_bar",
        ),
        _finish(4),
    )
    return Stage1DStory(TEAM_BATTLE, facts, scenes, {
        "match_id": facts.match_id,
        "home_form": asdict(home_form), "away_form": asdict(away_form),
        "source": "completed_prior_matches",
        "note": "descriptive_stats_not_a_prediction",
    })


def build_final_whistle(facts, *, frozen=None, stats=None):
    if facts.status != "finished" or facts.home_score is None or facts.away_score is None:
        raise ValueError("Final whistle needs a verified completed result.")
    if frozen is None and stats is None:
        raise ValueError("A full recap requires match statistics or a frozen forecast.")
    if stats is not None and stats.match_id != facts.match_id:
        raise ValueError("Statistics refer to a different match.")
    total = facts.home_score + facts.away_score
    result = (
        "Ничья" if facts.home_score == facts.away_score
        else f"Победа {facts.home_team if facts.home_score > facts.away_score else facts.away_team}"
    )
    # A finished fixture has its own final-score header, not a fictitious kickoff announcement.
    intro = (
        StoryScene(
            "hook", "После финального свистка",
            f"{facts.home_team} — {facts.away_team}",
            f"Завершилась встреча {facts.home_team} и {facts.away_team}.",
            3, "stage1d_brand",
        ),
        StoryScene(
            "fixture", facts.tournament_name,
            f"Матч завершён · {facts.home_score}:{facts.away_score}",
            f"Это {facts.tournament_name}. Игра завершена.", 4,
            "stage1d_fixture_flags",
        ),
    )
    if frozen is not None:
        if frozen.kickoff != facts.kickoff:
            raise ValueError("Pre-match snapshot belongs to a different fixture.")
        ph, pd, pa = _percentages(frozen)
        comparison = StoryScene(
            "forecast", "До матча: оценка 1X2",
            f"{ph}% · {pd}% · {pa}%",
            f"До матча модель давала {ph}, {pd} и {pa} процентов на исходы.",
            5, "stage1d_three_way_bar",
        )
        extra = {
            "prediction_snapshot_id": frozen.snapshot_id,
            "probabilities_exact": [frozen.p_home, frozen.p_draw, frozen.p_away],
            "model_version": frozen.model_version,
            "data_cutoff": frozen.data_cutoff.isoformat(),
        }
    else:
        comparison = StoryScene(
            "goals", "Результативность",
            f"Всего голов: {total}",
            f"Всего команды забили {total} голов.", 5, "stage1d_score_details",
        )
        extra = {}
    if stats is not None:
        if stats.home_shots_on_goal is not None:
            recap = StoryScene(
                "recap", "Удары в створ",
                f"{stats.home_shots_on_goal} — {stats.away_shots_on_goal}",
                f"Удары в створ: {stats.home_shots_on_goal} у хозяев и {stats.away_shots_on_goal} у гостей.",
                4, "stage1d_stats_comparison",
            )
        else:
            recap = StoryScene(
                "recap", "Ожидаемые голы",
                f"{stats.home_xg:.2f} — {stats.away_xg:.2f}",
                f"Показатель икс джи: {stats.home_xg:.2f} против {stats.away_xg:.2f}.",
                4, "stage1d_stats_comparison",
            )
    else:
        probabilities = (frozen.p_home, frozen.p_draw, frozen.p_away)
        predicted = max(range(3), key=lambda i: probabilities[i])
        actual = 0 if facts.home_score > facts.away_score else 2 if facts.away_score > facts.home_score else 1
        matches = predicted == actual
        recap = StoryScene(
            "recap", "Модель и реальность",
            "Самый вероятный исход совпал" if matches else "Самый вероятный исход не совпал",
            ("Самый вероятный исход модели совпал с результатом."
             if matches else "Самый вероятный исход модели не совпал с результатом."),
            4, "stage1d_model_settlement",
        )
    scenes = intro + (
        StoryScene(
            "score", "Финальный счёт",
            f"{facts.home_score}:{facts.away_score} · {result}",
            f"Финальный счёт {facts.home_score} — {facts.away_score}. {result}.",
            5, "stage1d_scoreboard",
        ),
        comparison,
        recap,
        _finish(3),
    )
    provenance = {
        "match_id": facts.match_id,
        "verified_final_score": [facts.home_score, facts.away_score],
        **extra,
    }
    if stats is not None:
        provenance["match_statistics"] = asdict(stats)
    return Stage1DStory(FINAL_WHISTLE, facts, scenes, provenance)
