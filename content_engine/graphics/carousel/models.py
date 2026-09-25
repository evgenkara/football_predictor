"""Immutable values for ordered static carousel presentation and results."""

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from content_engine.rendering.models import RenderRoundIn60, RenderRoundResult, RenderWeekendFixture


class CarouselSurface(str, Enum):
    POST = "carousel_post"


class CarouselSlideRole(str, Enum):
    COVER = "cover"
    SUMMARY = "summary"
    RESULT_BOARD = "result_board"
    HIGHLIGHTS = "highlights"
    MATCH = "match"
    TOP_FIXTURE = "top_fixture"
    CTA = "cta"


@dataclass(frozen=True, slots=True)
class WeekendRadarCarouselContent:
    content_item_id: int
    content_key: str
    timezone: str
    weekend_start: str
    weekend_end: str
    matches: tuple[RenderWeekendFixture, ...]
    cta: str


@dataclass(frozen=True, slots=True)
class RoundResultsCarouselContent:
    content_item_id: int
    content_key: str
    facts: RenderRoundIn60
    cta: str

    @property
    def matches(self) -> tuple[RenderRoundResult, ...]:
        return self.facts.result_matches


@dataclass(frozen=True, slots=True)
class CarouselSlideResult:
    position: int
    role: CarouselSlideRole
    rank: int | None
    match_id: int | None
    match_ids: tuple[int, ...]
    path: Path
    artifact_path: str
    width: int
    height: int
    format: str
    sha256: str
    file_size_bytes: int
    carousel_slide_render_id: int


@dataclass(frozen=True, slots=True)
class CarouselRenderResult:
    content_key: str
    surface: CarouselSurface
    carousel_format: str
    renderer_name: str
    renderer_version: str
    render_key: str
    slides: tuple[CarouselSlideResult, ...]
    manifest_path: Path
    manifest_artifact_path: str
    manifest_sha256: str
    manifest_file_size_bytes: int
    carousel_render_id: int

    @property
    def slide_count(self):
        return len(self.slides)
