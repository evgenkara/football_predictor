"""Immutable 4:5 Weekend Radar slide-role profiles."""

from dataclasses import dataclass
from types import MappingProxyType

from content_engine.graphics.models import GraphicSurfaceSpec
from content_engine.graphics.carousel.models import CarouselSlideRole, CarouselSurface
from content_engine.presentation import get_presentation_profile
from content_engine.rendering.layout import Bounds


@dataclass(frozen=True, slots=True)
class CarouselPresentationProfile:
    key: str
    role: CarouselSlideRole
    central_hierarchy: str
    spec: GraphicSurfaceSpec
    regions: tuple[tuple[str, Bounds], ...]
    content_type: str = "weekend_radar"

    def __post_init__(self):
        if not self.key or not self.central_hierarchy or not self.regions:
            raise ValueError("Carousel profile identifiers and regions are required.")
        safe = self.spec.safe_bounds
        names = set()
        for name, bounds in self.regions:
            if not name or name in names:
                raise ValueError("Carousel profile region names must be unique.")
            names.add(name)
            if not (
                safe.left <= bounds.left < bounds.right <= safe.right
                and safe.top <= bounds.top < bounds.bottom <= safe.bottom
            ):
                raise ValueError(f"{name} must remain inside the carousel safe area.")

    @property
    def visual(self):
        return get_presentation_profile(self.content_type).visual

    def bounds(self, name):
        for key, value in self.regions:
            if key == name:
                return value
        raise KeyError(name)


_SPEC = GraphicSurfaceSpec(CarouselSurface.POST, 1080, 1350, 72, 64, 72, 72)

_COVER = CarouselPresentationProfile(
    key="weekend_radar_cover.v1",
    role=CarouselSlideRole.COVER,
    central_hierarchy="editorial_weekend_cover",
    spec=_SPEC,
    regions=(
        ("logo", Bounds(72, 82, 116, 126)),
        ("brand", Bounds(132, 72, 1008, 136)),
        ("eyebrow", Bounds(92, 222, 988, 292)),
        ("count", Bounds(92, 330, 988, 570)),
        ("title", Bounds(92, 580, 988, 760)),
        ("context", Bounds(92, 806, 988, 876)),
        ("swipe", Bounds(92, 1128, 988, 1248)),
    ),
)

_MATCH = CarouselPresentationProfile(
    key="weekend_radar_match.v1",
    role=CarouselSlideRole.MATCH,
    central_hierarchy="ranked_fixture_editorial",
    spec=_SPEC,
    regions=(
        ("logo", Bounds(72, 82, 116, 126)),
        ("brand", Bounds(132, 72, 1008, 136)),
        ("rank", Bounds(82, 160, 360, 292)),
        ("competition", Bounds(340, 178, 998, 226)),
        ("kickoff", Bounds(340, 234, 998, 278)),
        ("home_crest", Bounds(112, 354, 432, 674)),
        ("away_crest", Bounds(648, 354, 968, 674)),
        ("home_team", Bounds(82, 690, 470, 798)),
        ("away_team", Bounds(610, 690, 998, 798)),
        ("versus", Bounds(474, 478, 606, 566)),
        ("signal_heading", Bounds(132, 878, 948, 924)),
        ("signal", Bounds(132, 932, 948, 1034)),
        ("probability", Bounds(132, 1038, 948, 1118)),
        ("footer", Bounds(100, 1180, 980, 1260)),
    ),
)

_TOP_MATCH = CarouselPresentationProfile(
    key="weekend_radar_top_match.v1",
    role=CarouselSlideRole.TOP_FIXTURE,
    central_hierarchy="top_fixture_editorial",
    spec=_SPEC,
    regions=(
        ("logo", Bounds(72, 82, 116, 126)),
        ("brand", Bounds(132, 72, 1008, 136)),
        ("rank", Bounds(82, 152, 300, 286)),
        ("top_fixture", Bounds(316, 166, 998, 218)),
        ("competition", Bounds(116, 292, 964, 338)),
        ("kickoff", Bounds(116, 344, 964, 388)),
        ("home_crest", Bounds(104, 422, 444, 762)),
        ("away_crest", Bounds(636, 422, 976, 762)),
        ("home_team", Bounds(82, 776, 470, 876)),
        ("away_team", Bounds(610, 776, 998, 876)),
        ("versus", Bounds(474, 548, 606, 640)),
        ("signal_heading", Bounds(132, 926, 948, 968)),
        ("signal", Bounds(132, 974, 948, 1066)),
        ("probability", Bounds(132, 1068, 948, 1132)),
        ("footer", Bounds(100, 1184, 980, 1260)),
    ),
)

_CTA = CarouselPresentationProfile(
    key="weekend_radar_cta.v1",
    role=CarouselSlideRole.CTA,
    central_hierarchy="editorial_app_close",
    spec=_SPEC,
    regions=(
        ("logo", Bounds(72, 82, 116, 126)),
        ("brand", Bounds(132, 72, 1008, 136)),
        ("eyebrow", Bounds(92, 280, 988, 344)),
        ("headline", Bounds(92, 382, 988, 660)),
        ("cta", Bounds(116, 720, 964, 906)),
        ("close", Bounds(92, 1086, 988, 1236)),
    ),
)

CAROUSEL_PRESENTATION_PROFILES = MappingProxyType(
    {profile.role: profile for profile in (_COVER, _MATCH, _TOP_MATCH, _CTA)}
)


def get_carousel_presentation_profile(role):
    try:
        selected = role if isinstance(role, CarouselSlideRole) else CarouselSlideRole(role)
        return CAROUSEL_PRESENTATION_PROFILES[selected]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Unsupported carousel slide role: {role!r}.") from exc
