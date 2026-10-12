"""Immutable 4:5 Round Results carousel slide-role profiles."""

from types import MappingProxyType

from content_engine.graphics.carousel.models import CarouselSlideRole, CarouselSurface
from content_engine.graphics.carousel.presentation import CarouselPresentationProfile
from content_engine.graphics.models import GraphicSurfaceSpec
from content_engine.rendering.layout import Bounds


_SPEC = GraphicSurfaceSpec(CarouselSurface.POST, 1080, 1350, 72, 64, 72, 72)


def _profile(key, role, hierarchy, regions):
    return CarouselPresentationProfile(
        key=key,
        role=role,
        central_hierarchy=hierarchy,
        spec=_SPEC,
        regions=regions,
        content_type="round_in_60",
    )


_COVER = _profile(
    "round_results_cover.v1",
    CarouselSlideRole.COVER,
    "broadcast_round_recap_cover",
    (
        ("logo", Bounds(72, 82, 116, 126)),
        ("brand", Bounds(132, 72, 1008, 136)),
        ("eyebrow", Bounds(92, 212, 988, 278)),
        ("competition", Bounds(92, 322, 988, 422)),
        ("round", Bounds(92, 440, 988, 580)),
        ("goals", Bounds(92, 668, 520, 820)),
        ("results", Bounds(560, 668, 988, 820)),
        ("status", Bounds(92, 850, 988, 930)),
        ("swipe", Bounds(92, 1110, 988, 1238)),
    ),
)

_SUMMARY = _profile(
    "round_results_summary.v1",
    CarouselSlideRole.SUMMARY,
    "broadcast_round_aggregate_grid",
    (
        ("logo", Bounds(72, 82, 116, 126)),
        ("brand", Bounds(132, 72, 1008, 136)),
        ("eyebrow", Bounds(92, 176, 988, 236)),
        ("context", Bounds(92, 242, 988, 296)),
        ("total_label", Bounds(112, 350, 968, 404)),
        ("total_value", Bounds(112, 410, 968, 566)),
        ("home_label", Bounds(92, 650, 366, 702)),
        ("home_value", Bounds(92, 710, 366, 824)),
        ("draw_label", Bounds(403, 650, 677, 702)),
        ("draw_value", Bounds(403, 710, 677, 824)),
        ("away_label", Bounds(714, 650, 988, 702)),
        ("away_value", Bounds(714, 710, 988, 824)),
        ("clean_label", Bounds(112, 936, 968, 990)),
        ("clean_value", Bounds(112, 998, 968, 1116)),
        ("status", Bounds(92, 1162, 988, 1248)),
    ),
)

_BOARD_REGIONS = [
    ("logo", Bounds(72, 82, 116, 126)),
    ("brand", Bounds(132, 72, 1008, 136)),
    ("eyebrow", Bounds(92, 164, 820, 226)),
    ("page", Bounds(824, 172, 988, 218)),
]
for _index in range(5):
    _top = 268 + _index * 188
    _bottom = _top + 142
    _BOARD_REGIONS.extend(
        (
            (f"home_crest_{_index}", Bounds(88, _top + 31, 168, _top + 111)),
            (f"home_team_{_index}", Bounds(174, _top + 16, 430, _bottom - 16)),
            (f"home_score_{_index}", Bounds(438, _top + 20, 504, _bottom - 20)),
            (f"dash_{_index}", Bounds(510, _top + 20, 570, _bottom - 20)),
            (f"away_score_{_index}", Bounds(576, _top + 20, 642, _bottom - 20)),
            (f"away_team_{_index}", Bounds(650, _top + 16, 906, _bottom - 16)),
            (f"away_crest_{_index}", Bounds(912, _top + 31, 992, _top + 111)),
        )
    )
_BOARD = _profile(
    "round_results_board.v1",
    CarouselSlideRole.RESULT_BOARD,
    "broadcast_five_row_scoreboard",
    tuple(_BOARD_REGIONS),
)

_HIGHLIGHTS = _profile(
    "round_results_highlights.v1",
    CarouselSlideRole.HIGHLIGHTS,
    "broadcast_factual_highlights",
    (
        ("logo", Bounds(72, 82, 116, 126)),
        ("brand", Bounds(132, 72, 1008, 136)),
        ("eyebrow", Bounds(92, 174, 988, 238)),
        ("label_0", Bounds(112, 316, 968, 368)),
        ("home_crest_0", Bounds(132, 410, 272, 550)),
        ("home_team_0", Bounds(100, 564, 406, 654)),
        ("score_0", Bounds(420, 420, 660, 548)),
        ("away_crest_0", Bounds(808, 410, 948, 550)),
        ("away_team_0", Bounds(674, 564, 980, 654)),
        ("label_1", Bounds(112, 752, 968, 804)),
        ("home_crest_1", Bounds(132, 846, 272, 986)),
        ("home_team_1", Bounds(100, 1000, 406, 1090)),
        ("score_1", Bounds(420, 856, 660, 984)),
        ("away_crest_1", Bounds(808, 846, 948, 986)),
        ("away_team_1", Bounds(674, 1000, 980, 1090)),
        ("footer", Bounds(92, 1174, 988, 1246)),
    ),
)

_CTA = _profile(
    "round_results_cta.v1",
    CarouselSlideRole.CTA,
    "broadcast_round_recap_close",
    (
        ("logo", Bounds(72, 82, 116, 126)),
        ("brand", Bounds(132, 72, 1008, 136)),
        ("eyebrow", Bounds(92, 302, 988, 368)),
        ("headline", Bounds(92, 410, 988, 626)),
        ("cta", Bounds(116, 704, 964, 900)),
        ("close", Bounds(92, 1170, 988, 1248)),
    ),
)

ROUND_RESULTS_PRESENTATION_PROFILES = MappingProxyType(
    {
        profile.role: profile
        for profile in (_COVER, _SUMMARY, _BOARD, _HIGHLIGHTS, _CTA)
    }
)


def get_round_results_profile(role):
    try:
        selected = role if isinstance(role, CarouselSlideRole) else CarouselSlideRole(role)
        return ROUND_RESULTS_PRESENTATION_PROFILES[selected]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Unsupported Round Results slide role: {role!r}.") from exc
