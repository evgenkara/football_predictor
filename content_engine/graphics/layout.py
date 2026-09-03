"""Deterministic structural layout for the GC-001 Prediction Card."""

from dataclasses import dataclass

from PIL import ImageDraw

from content_engine.generation.formatting import format_probability
from content_engine.graphics.models import GraphicSurface, PredictionCardContent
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
