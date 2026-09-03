"""Immutable still-image profiles; no motion or audio controls live here."""

from dataclasses import dataclass
from types import MappingProxyType

from content_engine.graphics.models import GraphicSurface, GraphicSurfaceSpec
from content_engine.presentation import get_presentation_profile
from content_engine.rendering.layout import Bounds


@dataclass(frozen=True, slots=True)
class GraphicPresentationProfile:
    key: str
    surface: GraphicSurface
    spec: GraphicSurfaceSpec
    logo_bounds: Bounds
    brand_bounds: Bounds
    title_bounds: Bounds
    competition_bounds: Bounds
    kickoff_bounds: Bounds
    home_crest_bounds: Bounds
    away_crest_bounds: Bounds
    home_team_bounds: Bounds
    away_team_bounds: Bounds
    versus_bounds: Bounds
    prediction_panel: Bounds
    prediction_label_bounds: Bounds
    probability_bounds: Bounds
    cta_bounds: Bounds

    def __post_init__(self):
        if not self.key:
            raise ValueError("Graphic profile key must be non-empty.")
        safe = self.spec.safe_bounds
        for name in (
            "logo_bounds",
            "brand_bounds",
            "title_bounds",
            "competition_bounds",
            "kickoff_bounds",
            "home_crest_bounds",
            "away_crest_bounds",
            "home_team_bounds",
            "away_team_bounds",
            "versus_bounds",
            "prediction_panel",
            "prediction_label_bounds",
            "probability_bounds",
            "cta_bounds",
        ):
            bounds = getattr(self, name)
            if not (
                safe.left <= bounds.left < bounds.right <= safe.right
                and safe.top <= bounds.top < bounds.bottom <= safe.bottom
            ):
                raise ValueError(f"{name} must remain inside the graphic safe area.")

    @property
    def visual(self):
        # The palette is the generic visual portion of the established prediction
        # identity. Motion and music profiles are deliberately not exposed here.
        return get_presentation_profile("prediction_of_day").visual


_POST = GraphicPresentationProfile(
    key="prediction_card_post.v1",
    surface=GraphicSurface.POST,
    spec=GraphicSurfaceSpec(GraphicSurface.POST, 1080, 1350, 72, 64, 72, 72),
    logo_bounds=Bounds(72, 84, 112, 124),
    brand_bounds=Bounds(72, 74, 1008, 134),
    title_bounds=Bounds(72, 146, 1008, 202),
    competition_bounds=Bounds(120, 228, 960, 272),
    kickoff_bounds=Bounds(120, 278, 960, 320),
    home_crest_bounds=Bounds(130, 350, 450, 670),
    away_crest_bounds=Bounds(630, 350, 950, 670),
    home_team_bounds=Bounds(82, 686, 482, 782),
    away_team_bounds=Bounds(598, 686, 998, 782),
    versus_bounds=Bounds(488, 564, 592, 638),
    prediction_panel=Bounds(88, 814, 992, 1138),
    prediction_label_bounds=Bounds(140, 862, 940, 940),
    probability_bounds=Bounds(140, 940, 940, 1086),
    cta_bounds=Bounds(100, 1190, 980, 1262),
)

_STORY = GraphicPresentationProfile(
    key="prediction_card_story.v1",
    surface=GraphicSurface.STORY,
    spec=GraphicSurfaceSpec(GraphicSurface.STORY, 1080, 1920, 76, 112, 76, 132),
    logo_bounds=Bounds(76, 143, 124, 191),
    brand_bounds=Bounds(76, 130, 1004, 202),
    title_bounds=Bounds(76, 232, 1004, 296),
    competition_bounds=Bounds(120, 344, 960, 398),
    kickoff_bounds=Bounds(120, 408, 960, 460),
    home_crest_bounds=Bounds(106, 520, 462, 876),
    away_crest_bounds=Bounds(618, 520, 974, 876),
    home_team_bounds=Bounds(82, 904, 482, 1028),
    away_team_bounds=Bounds(598, 904, 998, 1028),
    versus_bounds=Bounds(480, 674, 600, 754),
    prediction_panel=Bounds(86, 1092, 994, 1542),
    prediction_label_bounds=Bounds(140, 1152, 940, 1252),
    probability_bounds=Bounds(130, 1258, 950, 1468),
    cta_bounds=Bounds(100, 1640, 980, 1748),
)

GRAPHIC_PRESENTATION_PROFILES = MappingProxyType(
    {profile.surface: profile for profile in (_POST, _STORY)}
)


def coerce_graphic_surface(surface):
    if isinstance(surface, GraphicSurface):
        return surface
    try:
        return GraphicSurface(surface)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Unsupported graphic surface: {surface!r}.") from exc


def get_graphic_presentation_profile(surface):
    selected = coerce_graphic_surface(surface)
    return GRAPHIC_PRESENTATION_PROFILES[selected]
