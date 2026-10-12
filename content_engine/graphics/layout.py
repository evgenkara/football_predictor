"""Deterministic structural layout for the GC-001 Prediction Card."""

from dataclasses import dataclass
import math

from PIL import ImageDraw

from content_engine.generation.formatting import format_probability
from content_engine.graphics.models import (
    GraphicSurface,
    MatchPreviewCardContent,
    PredictionCardContent,
    StatBattleCardContent,
    StatBattleMetric,
)
from content_engine.graphics.presentation import GraphicPresentationProfile
from content_engine.rendering.layout import Bounds, FittedText, FontBook, fit_text


class GraphicLayoutError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class GraphicTextElement:
    key: str
    text: str
    fit: FittedText
    color: tuple[int, int, int]
    align: str = "center"
    spacing: int = 10

    @property
    def bounds(self):
        return self.fit.bounds


@dataclass(frozen=True, slots=True)
class GraphicCrestElement:
    key: str
    bounds: Bounds


@dataclass(frozen=True, slots=True)
class GraphicComparisonBarElement:
    key: str
    side: str
    value: float
    track_bounds: Bounds
    fill_bounds: Bounds


def comparison_bar_widths(home_value, away_value, max_width):
    """Normalize one persisted pair locally for visual comparison only."""

    values = (home_value, away_value)
    if (
        isinstance(max_width, bool)
        or not isinstance(max_width, int)
        or max_width <= 0
        or any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
            for value in values
        )
    ):
        raise ValueError("Comparison values and width must be finite and non-negative.")
    reference = max(float(value) for value in values)
    if reference == 0:
        return 0, 0
    return tuple(round(float(value) / reference * max_width) for value in values)


def format_stat_metric_value(metric, value):
    if not isinstance(metric, StatBattleMetric):
        raise TypeError("metric must be StatBattleMetric.")
    if metric.unit == "decimal":
        return f"{value:.1f}"
    if metric.unit == "percent":
        return f"{value:g}%"
    raise GraphicLayoutError(f"Unsupported Stat Battle metric unit {metric.unit!r}.")


@dataclass(frozen=True, slots=True)
class PredictionCardLayout:
    profile: GraphicPresentationProfile
    text_elements: tuple[GraphicTextElement, ...]
    crest_elements: tuple[GraphicCrestElement, ...]

    def text(self, key):
        for element in self.text_elements:
            if element.key == key:
                return element.text
        raise KeyError(key)

    def bounds(self):
        return (("logo", self.profile.logo_bounds),) + tuple(
            (element.key, element.bounds)
            for element in (*self.text_elements, *self.crest_elements)
        )


@dataclass(frozen=True, slots=True)
class MatchPreviewCardLayout:
    profile: GraphicPresentationProfile
    text_elements: tuple[GraphicTextElement, ...]
    crest_elements: tuple[GraphicCrestElement, ...]

    def text(self, key):
        for element in self.text_elements:
            if element.key == key:
                return element.text
        raise KeyError(key)

    def bounds(self):
        return (("logo", self.profile.logo_bounds),) + tuple(
            (element.key, element.bounds)
            for element in (*self.text_elements, *self.crest_elements)
        )


@dataclass(frozen=True, slots=True)
class StatBattleCardLayout:
    profile: GraphicPresentationProfile
    text_elements: tuple[GraphicTextElement, ...]
    crest_elements: tuple[GraphicCrestElement, ...]
    comparison_bars: tuple[GraphicComparisonBarElement, ...]

    def text(self, key):
        for element in self.text_elements:
            if element.key == key:
                return element.text
        raise KeyError(key)

    def bounds(self):
        return (
            (("logo", self.profile.logo_bounds),)
            + tuple(
                (element.key, element.bounds)
                for element in (*self.text_elements, *self.crest_elements)
            )
            + tuple(
                (f"{element.key}_{element.side}_track", element.track_bounds)
                for element in self.comparison_bars
            )
        )


def _fitted(
    draw,
    fonts,
    key,
    text,
    bounds,
    color,
    *,
    max_size,
    min_size,
    max_lines=1,
    spacing=10,
    align="center",
):
    try:
        fitted = fit_text(
            draw,
            text,
            bounds,
            max_size=max_size,
            min_size=min_size,
            max_lines=max_lines,
            spacing=spacing,
            font_loader=fonts.load,
        )
    except ValueError as exc:
        raise GraphicLayoutError(f"{key} cannot fit within its documented bounds.") from exc
    return GraphicTextElement(key, text, fitted, color, align, spacing)


def build_prediction_card_layout(
    content: PredictionCardContent,
    profile: GraphicPresentationProfile,
    draw: ImageDraw.ImageDraw,
    *,
    fonts=None,
):
    if not isinstance(content, PredictionCardContent):
        raise TypeError("content must be PredictionCardContent.")
    if not isinstance(profile, GraphicPresentationProfile):
        raise TypeError("profile must be GraphicPresentationProfile.")
    font_book = fonts or FontBook()
    visual = profile.visual
    story = profile.surface == GraphicSurface.STORY
    elements = (
        _fitted(
            draw,
            font_book,
            "brand",
            "MAGICSCORE",
            profile.brand_bounds,
            visual.text_primary,
            max_size=52 if story else 44,
            min_size=36,
        ),
        _fitted(
            draw,
            font_book,
            "title",
            "PREDICTION OF THE DAY",
            profile.title_bounds,
            visual.primary,
            max_size=36 if story else 30,
            min_size=24,
        ),
        _fitted(
            draw,
            font_book,
            "competition",
            content.competition.upper(),
            profile.competition_bounds,
            visual.text_primary,
            max_size=34 if story else 28,
            min_size=20,
            max_lines=1,
        ),
        _fitted(
            draw,
            font_book,
            "kickoff",
            content.kickoff_display,
            profile.kickoff_bounds,
            visual.text_secondary,
            max_size=28 if story else 24,
            min_size=18,
        ),
        _fitted(
            draw,
            font_book,
            "home_team",
            content.home_team.upper(),
            profile.home_team_bounds,
            visual.text_primary,
            max_size=58 if story else 46,
            min_size=28,
            max_lines=2,
            spacing=8,
        ),
        _fitted(
            draw,
            font_book,
            "away_team",
            content.away_team.upper(),
            profile.away_team_bounds,
            visual.text_primary,
            max_size=58 if story else 46,
            min_size=28,
            max_lines=2,
            spacing=8,
        ),
        _fitted(
            draw,
            font_book,
            "versus",
            "VS",
            profile.versus_bounds,
            visual.text_secondary,
            max_size=42 if story else 36,
            min_size=28,
        ),
        _fitted(
            draw,
            font_book,
            "prediction_label",
            content.prediction_label.upper(),
            profile.prediction_label_bounds,
            visual.text_primary,
            max_size=56 if story else 46,
            min_size=28,
            max_lines=2,
            spacing=8,
        ),
        _fitted(
            draw,
            font_book,
            "probability",
            format_probability(content.probability),
            profile.probability_bounds,
            visual.primary,
            max_size=206 if story else 146,
            min_size=110,
        ),
        _fitted(
            draw,
            font_book,
            "cta",
            content.cta,
            profile.cta_bounds,
            visual.text_secondary,
            max_size=34 if story else 28,
            min_size=20,
            max_lines=2,
            spacing=8,
        ),
    )
    return PredictionCardLayout(
        profile=profile,
        text_elements=elements,
        crest_elements=(
            GraphicCrestElement("home_crest", profile.home_crest_bounds),
            GraphicCrestElement("away_crest", profile.away_crest_bounds),
        ),
    )


def _fact_bounds(bounds):
    label_height = 24
    return (
        Bounds(bounds.left, bounds.top, bounds.right, bounds.top + label_height),
        Bounds(bounds.left, bounds.top + label_height + 4, bounds.right, bounds.bottom),
    )


def build_match_preview_layout(
    content: MatchPreviewCardContent,
    profile: GraphicPresentationProfile,
    draw: ImageDraw.ImageDraw,
    *,
    fonts=None,
):
    if not isinstance(content, MatchPreviewCardContent):
        raise TypeError("content must be MatchPreviewCardContent.")
    if not isinstance(profile, GraphicPresentationProfile):
        raise TypeError("profile must be GraphicPresentationProfile.")
    if profile.content_type != "match_preview" or profile.preview_panel is None:
        raise TypeError("profile must be a Match Preview graphic profile.")
    if len(content.preview_facts) > len(profile.preview_fact_bounds):
        raise GraphicLayoutError("Preview facts exceed the documented layout capacity.")

    font_book = fonts or FontBook()
    visual = profile.visual
    story = profile.surface == GraphicSurface.STORY
    elements = [
        _fitted(
            draw, font_book, "brand", "MAGICSCORE", profile.brand_bounds,
            visual.text_primary, max_size=52 if story else 44, min_size=36,
        ),
        _fitted(
            draw, font_book, "title", "MATCH PREVIEW", profile.title_bounds,
            visual.primary, max_size=44 if story else 38, min_size=28,
        ),
        _fitted(
            draw, font_book, "competition", content.competition.upper(),
            profile.competition_bounds, visual.text_primary,
            max_size=34 if story else 30, min_size=20,
        ),
        _fitted(
            draw, font_book, "kickoff", content.kickoff_display,
            profile.kickoff_bounds, visual.text_secondary,
            max_size=28 if story else 24, min_size=18,
        ),
        _fitted(
            draw, font_book, "home_team", content.home_team.upper(),
            profile.home_team_bounds, visual.text_primary,
            max_size=54 if story else 46, min_size=28, max_lines=2, spacing=6,
        ),
        _fitted(
            draw, font_book, "away_team", content.away_team.upper(),
            profile.away_team_bounds, visual.text_primary,
            max_size=54 if story else 46, min_size=28, max_lines=2, spacing=6,
        ),
        _fitted(
            draw, font_book, "versus", "VS", profile.versus_bounds,
            visual.accent, max_size=46 if story else 42, min_size=30,
        ),
        _fitted(
            draw, font_book, "cta", content.cta, profile.cta_bounds,
            visual.text_secondary, max_size=28 if story else 26, min_size=18,
            max_lines=2, spacing=6,
        ),
    ]
    for index, (fact, bounds) in enumerate(
        zip(content.preview_facts, profile.preview_fact_bounds)
    ):
        label_bounds, text_bounds = _fact_bounds(bounds)
        elements.extend(
            (
                _fitted(
                    draw, font_book, f"preview_fact_{index}_label", fact.label,
                    label_bounds, visual.primary, max_size=19, min_size=15,
                    align="left",
                ),
                _fitted(
                    draw, font_book, f"preview_fact_{index}", fact.text,
                    text_bounds, visual.text_primary,
                    max_size=23 if story else 24, min_size=17,
                    max_lines=3, spacing=4, align="left",
                ),
            )
        )
    return MatchPreviewCardLayout(
        profile=profile,
        text_elements=tuple(elements),
        crest_elements=(
            GraphicCrestElement("home_crest", profile.home_crest_bounds),
            GraphicCrestElement("away_crest", profile.away_crest_bounds),
        ),
    )


def _stat_metric_regions(bounds):
    centre = (bounds.left + bounds.right) // 2
    label_height = 30
    value_top = bounds.top + label_height + 2
    value_bottom = value_top + 42
    bar_top = value_bottom + 8
    bar_bottom = min(bounds.bottom - 10, bar_top + 24)
    label = Bounds(bounds.left + 120, bounds.top + 2, bounds.right - 120, bounds.top + label_height)
    home_value = Bounds(bounds.left + 16, value_top, centre - 34, value_bottom)
    away_value = Bounds(centre + 34, value_top, bounds.right - 16, value_bottom)
    home_track = Bounds(bounds.left + 20, bar_top, centre - 34, bar_bottom)
    away_track = Bounds(centre + 34, bar_top, bounds.right - 20, bar_bottom)
    return label, home_value, away_value, home_track, away_track


def build_stat_battle_layout(
    content: StatBattleCardContent,
    profile: GraphicPresentationProfile,
    draw: ImageDraw.ImageDraw,
    *,
    fonts=None,
):
    if not isinstance(content, StatBattleCardContent):
        raise TypeError("content must be StatBattleCardContent.")
    if not isinstance(profile, GraphicPresentationProfile):
        raise TypeError("profile must be GraphicPresentationProfile.")
    if profile.content_type != "stat_battle" or profile.metric_panel_bounds is None:
        raise TypeError("profile must be a Stat Battle graphic profile.")
    if len(content.metrics) != len(profile.metric_row_bounds):
        raise GraphicLayoutError(
            "Stat Battle metrics must exactly fill the governed profile capacity."
        )

    font_book = fonts or FontBook()
    visual = profile.visual
    story = profile.surface == GraphicSurface.STORY
    elements = [
        _fitted(
            draw, font_book, "brand", "MAGICSCORE", profile.brand_bounds,
            visual.text_primary, max_size=52 if story else 44, min_size=36,
        ),
        _fitted(
            draw, font_book, "title", "STAT BATTLE", profile.title_bounds,
            visual.primary, max_size=48 if story else 40, min_size=30,
        ),
        _fitted(
            draw, font_book, "competition", content.competition.upper(),
            profile.competition_bounds, visual.text_primary,
            max_size=30 if story else 25, min_size=18,
        ),
        _fitted(
            draw, font_book, "kickoff", content.kickoff_display,
            profile.kickoff_bounds, visual.text_secondary,
            max_size=25 if story else 21, min_size=17,
        ),
        _fitted(
            draw, font_book, "home_team", content.home_team.upper(),
            profile.home_team_bounds, visual.text_primary,
            max_size=39 if story else 34, min_size=20,
            max_lines=2, spacing=4,
        ),
        _fitted(
            draw, font_book, "away_team", content.away_team.upper(),
            profile.away_team_bounds, visual.text_primary,
            max_size=39 if story else 34, min_size=20,
            max_lines=2, spacing=4,
        ),
        _fitted(
            draw, font_book, "versus", "VS", profile.versus_bounds,
            visual.accent, max_size=42 if story else 36, min_size=28,
        ),
        _fitted(
            draw, font_book, "cta", content.cta, profile.cta_bounds,
            visual.text_secondary, max_size=28 if story else 25, min_size=18,
            max_lines=2, spacing=6,
        ),
    ]
    bars = []
    for index, (metric, row) in enumerate(zip(content.metrics, profile.metric_row_bounds)):
        label_bounds, home_value_bounds, away_value_bounds, home_track, away_track = (
            _stat_metric_regions(row)
        )
        elements.extend(
            (
                _fitted(
                    draw, font_book, f"metric_{index}_label", metric.label,
                    label_bounds, visual.text_secondary,
                    max_size=21 if story else 18, min_size=15,
                ),
                _fitted(
                    draw, font_book, f"metric_{index}_home_value",
                    format_stat_metric_value(metric, metric.home_value),
                    home_value_bounds, visual.home_side,
                    max_size=36 if story else 31, min_size=24,
                ),
                _fitted(
                    draw, font_book, f"metric_{index}_away_value",
                    format_stat_metric_value(metric, metric.away_value),
                    away_value_bounds, visual.away_side,
                    max_size=36 if story else 31, min_size=24,
                ),
            )
        )
        max_width = min(home_track.width, away_track.width)
        home_width, away_width = comparison_bar_widths(
            metric.home_value, metric.away_value, max_width
        )
        bars.extend(
            (
                GraphicComparisonBarElement(
                    metric.key,
                    "home",
                    metric.home_value,
                    home_track,
                    Bounds(
                        home_track.right - home_width,
                        home_track.top,
                        home_track.right,
                        home_track.bottom,
                    ),
                ),
                GraphicComparisonBarElement(
                    metric.key,
                    "away",
                    metric.away_value,
                    away_track,
                    Bounds(
                        away_track.left,
                        away_track.top,
                        away_track.left + away_width,
                        away_track.bottom,
                    ),
                ),
            )
        )
    return StatBattleCardLayout(
        profile=profile,
        text_elements=tuple(elements),
        crest_elements=(
            GraphicCrestElement("home_crest", profile.home_crest_bounds),
            GraphicCrestElement("away_crest", profile.away_crest_bounds),
        ),
        comparison_bars=tuple(bars),
    )
