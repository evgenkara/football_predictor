"""Immutable still-image profiles; no motion or audio controls live here."""

from dataclasses import dataclass
from types import MappingProxyType

from content_engine.graphics.models import GraphicSurface, GraphicSurfaceSpec
from content_engine.presentation import get_presentation_profile
from content_engine.rendering.layout import Bounds


@dataclass(frozen=True, slots=True)
class GraphicPresentationProfile:
    key: str
    content_type: str
    central_hierarchy: str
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
    prediction_panel: Bounds | None
    prediction_label_bounds: Bounds | None
    probability_bounds: Bounds | None
    cta_bounds: Bounds
    preview_panel: Bounds | None = None
    preview_fact_bounds: tuple[Bounds, ...] = ()
    metric_panel_bounds: Bounds | None = None
    metric_row_bounds: tuple[Bounds, ...] = ()

    def __post_init__(self):
        if not self.key or not self.content_type or not self.central_hierarchy:
            raise ValueError("Graphic profile identifiers must be non-empty.")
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
            "cta_bounds",
        ):
            bounds = getattr(self, name)
            if not (
                safe.left <= bounds.left < bounds.right <= safe.right
                and safe.top <= bounds.top < bounds.bottom <= safe.bottom
            ):
                raise ValueError(f"{name} must remain inside the graphic safe area.")
        optional_bounds = (
            ("prediction_panel", self.prediction_panel),
            ("prediction_label_bounds", self.prediction_label_bounds),
            ("probability_bounds", self.probability_bounds),
            ("preview_panel", self.preview_panel),
            ("metric_panel_bounds", self.metric_panel_bounds),
        ) + tuple(
            (f"preview_fact_bounds[{index}]", bounds)
            for index, bounds in enumerate(self.preview_fact_bounds)
        ) + tuple(
            (f"metric_row_bounds[{index}]", bounds)
            for index, bounds in enumerate(self.metric_row_bounds)
        )
        for name, bounds in optional_bounds:
            if bounds is not None and not (
                safe.left <= bounds.left < bounds.right <= safe.right
                and safe.top <= bounds.top < bounds.bottom <= safe.bottom
            ):
                raise ValueError(f"{name} must remain inside the graphic safe area.")
        if self.metric_row_bounds and self.metric_panel_bounds is None:
            raise ValueError("Metric rows require a metric panel.")
        for index, bounds in enumerate(self.metric_row_bounds):
            panel = self.metric_panel_bounds
            if not (
                panel.left <= bounds.left < bounds.right <= panel.right
                and panel.top <= bounds.top < bounds.bottom <= panel.bottom
            ):
                raise ValueError(
                    f"metric_row_bounds[{index}] must remain inside the metric panel."
                )

    @property
    def visual(self):
        # Only the established static palette is exposed. Motion and music
        # controls remain outside the graphic architecture.
        return get_presentation_profile(self.content_type).visual


_POST = GraphicPresentationProfile(
    key="prediction_card_post.v1",
    content_type="prediction_of_day",
    central_hierarchy="side_by_side_probability",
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
    content_type="prediction_of_day",
    central_hierarchy="side_by_side_probability",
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

_MATCH_PREVIEW_POST = GraphicPresentationProfile(
    key="match_preview_post.v1",
    content_type="match_preview",
    central_hierarchy="matchday_side_by_side",
    surface=GraphicSurface.POST,
    spec=GraphicSurfaceSpec(GraphicSurface.POST, 1080, 1350, 72, 64, 72, 72),
    logo_bounds=Bounds(72, 84, 112, 124),
    brand_bounds=Bounds(72, 74, 1008, 134),
    title_bounds=Bounds(72, 148, 1008, 214),
    competition_bounds=Bounds(112, 246, 968, 292),
    kickoff_bounds=Bounds(112, 300, 968, 344),
    home_crest_bounds=Bounds(104, 382, 444, 722),
    away_crest_bounds=Bounds(636, 382, 976, 722),
    home_team_bounds=Bounds(82, 738, 470, 838),
    away_team_bounds=Bounds(610, 738, 998, 838),
    versus_bounds=Bounds(474, 526, 606, 616),
    prediction_panel=None,
    prediction_label_bounds=None,
    probability_bounds=None,
    preview_panel=Bounds(86, 866, 994, 1166),
    preview_fact_bounds=(
        Bounds(130, 892, 950, 1018),
        Bounds(130, 1034, 950, 1142),
    ),
    cta_bounds=Bounds(100, 1192, 980, 1266),
)

_MATCH_PREVIEW_STORY = GraphicPresentationProfile(
    key="match_preview_story.v1",
    content_type="match_preview",
    central_hierarchy="matchday_vertical_fixture",
    surface=GraphicSurface.STORY,
    spec=GraphicSurfaceSpec(GraphicSurface.STORY, 1080, 1920, 76, 112, 76, 132),
    logo_bounds=Bounds(76, 143, 124, 191),
    brand_bounds=Bounds(76, 130, 1004, 202),
    title_bounds=Bounds(76, 232, 1004, 304),
    competition_bounds=Bounds(108, 346, 972, 400),
    kickoff_bounds=Bounds(108, 412, 972, 464),
    home_crest_bounds=Bounds(350, 500, 730, 880),
    away_crest_bounds=Bounds(350, 1054, 730, 1434),
    home_team_bounds=Bounds(130, 886, 950, 966),
    away_team_bounds=Bounds(130, 1440, 950, 1518),
    versus_bounds=Bounds(450, 970, 630, 1050),
    prediction_panel=None,
    prediction_label_bounds=None,
    probability_bounds=None,
    preview_panel=Bounds(92, 1538, 988, 1718),
    preview_fact_bounds=(
        Bounds(132, 1556, 948, 1634),
        Bounds(132, 1646, 948, 1704),
    ),
    cta_bounds=Bounds(100, 1738, 980, 1788),
)

_STAT_BATTLE_POST = GraphicPresentationProfile(
    key="stat_battle_post.v1",
    content_type="stat_battle",
    central_hierarchy="horizontal_metric_comparison_lab",
    surface=GraphicSurface.POST,
    spec=GraphicSurfaceSpec(GraphicSurface.POST, 1080, 1350, 72, 64, 72, 72),
    logo_bounds=Bounds(72, 82, 112, 122),
    brand_bounds=Bounds(72, 72, 1008, 130),
    title_bounds=Bounds(72, 134, 1008, 188),
    competition_bounds=Bounds(104, 202, 976, 238),
    kickoff_bounds=Bounds(104, 240, 976, 276),
    home_crest_bounds=Bounds(128, 292, 328, 492),
    away_crest_bounds=Bounds(752, 292, 952, 492),
    home_team_bounds=Bounds(82, 500, 454, 566),
    away_team_bounds=Bounds(626, 500, 998, 566),
    versus_bounds=Bounds(478, 350, 602, 424),
    prediction_panel=None,
    prediction_label_bounds=None,
    probability_bounds=None,
    metric_panel_bounds=Bounds(76, 584, 1004, 1158),
    metric_row_bounds=(
        Bounds(96, 600, 984, 728),
        Bounds(96, 738, 984, 866),
        Bounds(96, 876, 984, 1004),
        Bounds(96, 1014, 984, 1142),
    ),
    cta_bounds=Bounds(100, 1190, 980, 1264),
)

_STAT_BATTLE_STORY = GraphicPresentationProfile(
    key="stat_battle_story.v1",
    content_type="stat_battle",
    central_hierarchy="vertical_metric_comparison_lab",
    surface=GraphicSurface.STORY,
    spec=GraphicSurfaceSpec(GraphicSurface.STORY, 1080, 1920, 76, 112, 76, 132),
    logo_bounds=Bounds(76, 142, 124, 190),
    brand_bounds=Bounds(76, 128, 1004, 202),
    title_bounds=Bounds(76, 218, 1004, 286),
    competition_bounds=Bounds(104, 310, 976, 358),
    kickoff_bounds=Bounds(104, 364, 976, 412),
    home_crest_bounds=Bounds(130, 454, 410, 734),
    away_crest_bounds=Bounds(670, 454, 950, 734),
    home_team_bounds=Bounds(84, 748, 458, 838),
    away_team_bounds=Bounds(622, 748, 996, 838),
    versus_bounds=Bounds(478, 550, 602, 638),
    prediction_panel=None,
    prediction_label_bounds=None,
    probability_bounds=None,
    metric_panel_bounds=Bounds(82, 872, 998, 1638),
    metric_row_bounds=(
        Bounds(104, 894, 976, 1062),
        Bounds(104, 1074, 976, 1242),
        Bounds(104, 1254, 976, 1422),
        Bounds(104, 1434, 976, 1602),
    ),
    cta_bounds=Bounds(100, 1680, 980, 1780),
)

GRAPHIC_PRESENTATION_PROFILES = MappingProxyType(
    {profile.surface: profile for profile in (_POST, _STORY)}
)

GRAPHIC_FORMAT_PROFILES = MappingProxyType(
    {
        "prediction_of_day": GRAPHIC_PRESENTATION_PROFILES,
        "match_preview": MappingProxyType(
            {
                profile.surface: profile
                for profile in (_MATCH_PREVIEW_POST, _MATCH_PREVIEW_STORY)
            }
        ),
        "stat_battle": MappingProxyType(
            {
                profile.surface: profile
                for profile in (_STAT_BATTLE_POST, _STAT_BATTLE_STORY)
            }
        ),
    }
)


def coerce_graphic_surface(surface):
    if isinstance(surface, GraphicSurface):
        return surface
    try:
        return GraphicSurface(surface)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Unsupported graphic surface: {surface!r}.") from exc


def get_graphic_presentation_profile(surface, *, content_type="prediction_of_day"):
    selected = coerce_graphic_surface(surface)
    try:
        return GRAPHIC_FORMAT_PROFILES[content_type][selected]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Unsupported graphic format: {content_type!r}.") from exc
