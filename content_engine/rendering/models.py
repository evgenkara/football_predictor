"""Immutable values passed between Magicscore rendering stages."""

from dataclasses import dataclass
from enum import Enum
from typing import Any

from content_engine.assets.models import RenderAssetBundle, RenderCrestAsset


class SceneType(str, Enum):
    BRAND_INTRO = "brand_intro"
    MATCH_TITLE = "match_title"
    PRIMARY_SIGNAL = "primary_signal"
    SUPPORTING_SIGNAL = "supporting_signal"
    MATCH_CONTEXT = "match_context"
    STAT_COMPARISON = "stat_comparison"
    FINAL_SCORE = "final_score"
    REVIEW_SIGNAL = "review_signal"
    WEEKEND_INTRO = "weekend_intro"
    WEEKEND_FIXTURE = "weekend_fixture"
    ROUND_TITLE = "round_title"
    ROUND_NUMBERS = "round_numbers"
    ROUND_RESULTS = "round_results"
    ROUND_HIGHLIGHT = "round_highlight"
    ROUND_SUMMARY = "round_summary"
    CTA = "cta"


@dataclass(frozen=True, slots=True)
class RenderMatch:
    home_team: str
    away_team: str
    tournament: str
    kickoff_at: str
    kickoff_display: str = ""
    home_team_id: int | None = None
    away_team_id: int | None = None


@dataclass(frozen=True, slots=True)
class RenderSignal:
    label: str
    probability: float
    team: str | None = None


@dataclass(frozen=True, slots=True)
class RenderStatMetric:
    key: str
    label: str
    home_value: float
    away_value: float
    unit: str
    lower_is_better: bool = False


@dataclass(frozen=True, slots=True)
class RenderStatBattle:
    window: int
    home_sample_size: int
    away_sample_size: int
    metrics: tuple[RenderStatMetric, ...]


@dataclass(frozen=True, slots=True)
class RenderFinalScore:
    home_score: int
    away_score: int


@dataclass(frozen=True, slots=True)
class RenderReviewSignal:
    market: str
    label: str
    probability: float
    outcome_status: str


@dataclass(frozen=True, slots=True)
class RenderPostMatchReview:
    final_score: RenderFinalScore
    signals: tuple[RenderReviewSignal, ...]


@dataclass(frozen=True, slots=True)
class RenderWeekendFixture:
    rank: int
    match_id: int
    home_team_id: int
    away_team_id: int
    home_team: str
    away_team: str
    tournament: str
    kickoff_at: str
    kickoff_display: str
    prediction_snapshot_id: int | None
    signal_market: str | None = None
    signal_label: str | None = None
    signal_probability: float | None = None


@dataclass(frozen=True, slots=True)
class RenderWeekendRadar:
    timezone: str
    weekend_start: str
    weekend_end: str
    matches: tuple[RenderWeekendFixture, ...]


@dataclass(frozen=True, slots=True)
class RenderRoundResult:
    position: int
    match_id: int
    home_team_id: int
    away_team_id: int
    home_team: str
    away_team: str
    kickoff_at: str
    home_score: int
    away_score: int
    total_goals: int
    goal_difference: int
    winner: str
    clean_sheet: bool


@dataclass(frozen=True, slots=True)
class RenderRoundIn60:
    tournament_id: int
    tournament: str
    season_id: int
    season: str
    round_number: int
    persisted_member_count: int
    result_match_count: int
    postponed_count: int
    cancelled_count: int
    abandoned_count: int
    awarded_count: int
    walkover_count: int
    total_goals: int
    home_wins: int
    away_wins: int
    draws: int
    clean_sheet_wins: int
    result_matches: tuple[RenderRoundResult, ...]
    highest_scoring_match: RenderRoundResult
    biggest_winning_margin: RenderRoundResult | None
    highest_scoring_draw: RenderRoundResult | None
    most_goals_by_one_team_match: RenderRoundResult


@dataclass(frozen=True, slots=True)
class RenderContent:
    content_type: str
    title: str
    hook: str
    script_text: str
    match: RenderMatch
    context: str
    cta: str
    signals: tuple[RenderSignal, ...]
    format_data: Any = None
    language: str = "en"


@dataclass(frozen=True, slots=True)
class Scene:
    key: str
    start_ms: int
    duration_ms: int
    scene_type: SceneType
    eyebrow: str
    headline: str
    body: str = ""
    probability: float | None = None
    crest_role: str = "both"
    metric_key: str | None = None
    metric_label: str | None = None
    home_value: float | None = None
    away_value: float | None = None
    value_unit: str | None = None
    lower_is_better: bool = False
    home_score: int | None = None
    away_score: int | None = None
    market: str | None = None
    outcome_status: str | None = None
    rank: int | None = None
    home_team_id: int | None = None
    away_team_id: int | None = None
    signal_label: str | None = None
    round_number: int | None = None
    result_rows: tuple[RenderRoundResult, ...] = ()
    result_match_count: int | None = None
    persisted_member_count: int | None = None
    total_goals: int | None = None
    home_wins: int | None = None
    away_wins: int | None = None
    draws: int | None = None
    postponed_count: int | None = None
    cancelled_count: int | None = None
    abandoned_count: int | None = None

    @property
    def end_ms(self):
        return self.start_ms + self.duration_ms


@dataclass(frozen=True, slots=True)
class Timeline:
    scenes: tuple[Scene, ...]

    @property
    def duration_ms(self):
        return self.scenes[-1].end_ms if self.scenes else 0
