"""Immutable values used by the static graphic presentation layer."""

from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class GraphicSurface(str, Enum):
    POST = "post"
    STORY = "story"


@dataclass(frozen=True, slots=True)
class GraphicSurfaceSpec:
    surface: GraphicSurface
    width: int
    height: int
    safe_left: int
    safe_top: int
    safe_right: int
    safe_bottom: int

    @property
    def safe_bounds(self):
        from content_engine.rendering.layout import Bounds

        return Bounds(
            self.safe_left,
            self.safe_top,
            self.width - self.safe_right,
            self.height - self.safe_bottom,
        )


@dataclass(frozen=True, slots=True)
class PredictionCardContent:
    content_item_id: int
    content_key: str
    prediction_snapshot_id: int
    home_team_id: int
    away_team_id: int
    home_team: str
    away_team: str
    competition: str
    kickoff_display: str
    prediction_market: str
    prediction_label: str
    probability: float
    cta: str


@dataclass(frozen=True, slots=True)
class MatchPreviewFact:
    kind: str
    label: str
    text: str


@dataclass(frozen=True, slots=True)
class MatchPreviewCardContent:
    content_item_id: int
    content_key: str
    prediction_snapshot_id: int | None
    home_team_id: int
    away_team_id: int
    home_team: str
    away_team: str
    competition: str
    kickoff_display: str
    preview_facts: tuple[MatchPreviewFact, ...]
    cta: str


@dataclass(frozen=True, slots=True)
class StatBattleMetric:
    key: str
    label: str
    home_value: float
    away_value: float
    unit: str
    lower_is_better: bool


@dataclass(frozen=True, slots=True)
class StatBattleCardContent:
    content_item_id: int
    content_key: str
    match_id: int
    prediction_snapshot_id: None
    home_team_id: int
    away_team_id: int
    home_team: str
    away_team: str
    competition: str
    kickoff_display: str
    window: int
    home_sample_size: int
    away_sample_size: int
    metrics: tuple[StatBattleMetric, ...]
    cta: str


@dataclass(frozen=True, slots=True)
class GraphicRenderResult:
    content_key: str
    surface: GraphicSurface
    path: Path
    artifact_path: str
    width: int
    height: int
    format: str
    renderer_name: str
    renderer_version: str
    sha256: str
    file_size_bytes: int
    render_key: str
    prediction_snapshot_id: int | None
    graphic_render_id: int
