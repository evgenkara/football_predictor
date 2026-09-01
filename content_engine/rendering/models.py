"""Immutable values passed between Magicscore rendering stages."""

from dataclasses import dataclass
from enum import Enum

from content_engine.assets.models import RenderAssetBundle, RenderCrestAsset


class SceneType(str, Enum):
    BRAND_INTRO = "brand_intro"
    MATCH_TITLE = "match_title"
    PRIMARY_SIGNAL = "primary_signal"
    SUPPORTING_SIGNAL = "supporting_signal"
    MATCH_CONTEXT = "match_context"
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
class RenderContent:
    content_type: str
    title: str
    hook: str
    script_text: str
    match: RenderMatch
    context: str
    cta: str
    signals: tuple[RenderSignal, ...]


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

    @property
    def end_ms(self):
        return self.start_ms + self.duration_ms


@dataclass(frozen=True, slots=True)
class Timeline:
    scenes: tuple[Scene, ...]

    @property
    def duration_ms(self):
        return self.scenes[-1].end_ms if self.scenes else 0
