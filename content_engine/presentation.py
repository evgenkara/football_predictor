"""Immutable Magicscore show identities shared by rendering and audio."""

from dataclasses import dataclass
from math import isfinite
from types import MappingProxyType


RGB = tuple[int, int, int]


def _validate_rgb(value, name):
    if (
        not isinstance(value, tuple)
        or len(value) != 3
        or any(isinstance(channel, bool) or not isinstance(channel, int) or not 0 <= channel <= 255 for channel in value)
    ):
        raise ValueError(f"{name} must be an RGB integer tuple.")


def relative_luminance(color):
    _validate_rgb(color, "color")
    channels = []
    for channel in color:
        normalized = channel / 255
        channels.append(normalized / 12.92 if normalized <= 0.04045 else ((normalized + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(first, second):
    high, low = sorted((relative_luminance(first), relative_luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@dataclass(frozen=True, slots=True)
class VisualTheme:
    key: str
    background_style: str
    surface_style: str
    background: RGB
    background_secondary: RGB
    surface: RGB
    surface_alt: RGB
    primary: RGB
    secondary: RGB
    accent: RGB
    text_primary: RGB
    text_secondary: RGB
    line: RGB
    home_side: RGB
    away_side: RGB
    positive: RGB
    negative: RGB
    glow: RGB
    shadow: RGB
    high_key: bool = False

    def __post_init__(self):
        if not self.key or not self.background_style or not self.surface_style:
            raise ValueError("Visual theme identifiers must be non-empty.")
        for name in (
            "background", "background_secondary", "surface", "surface_alt",
            "primary", "secondary", "accent", "text_primary", "text_secondary",
            "line", "home_side", "away_side", "positive", "negative", "glow", "shadow",
        ):
            _validate_rgb(getattr(self, name), name)
        if contrast_ratio(self.text_primary, self.surface) < 4.5:
            raise ValueError("Primary text must have readable surface contrast.")
        if contrast_ratio(self.text_secondary, self.surface) < 3.0:
            raise ValueError("Secondary text must have readable surface contrast.")

    @property
    def palette_signature(self):
        return tuple(getattr(self, name) for name in (
            "background", "surface", "primary", "secondary", "accent",
            "text_primary", "text_secondary", "home_side", "away_side",
        ))

    # Compatibility aliases keep the shared compositor semantic and compact.
    @property
    def surface_elevated(self):
        return self.surface_alt

    @property
    def accent_primary(self):
        return self.primary

    @property
    def accent_secondary(self):
        return self.secondary

    @property
    def highlight(self):
        return self.glow

    @property
    def football_green(self):
        return self.positive

    @property
    def success(self):
        return self.positive

    @property
    def error(self):
        return self.negative

    @property
    def grid(self):
        return self.line


@dataclass(frozen=True, slots=True)
class MotionProfile:
    key: str
    transition_style: str
    intro_motif: str
    camera_zoom_max: float
    drift_scale: float
    sweep_speed_scale: float
    light_intensity: float
    grid_opacity: float
    pitch_opacity: float
    particle_density: float
    panel_direction: int

    def __post_init__(self):
        if not self.key or not self.transition_style or not self.intro_motif:
            raise ValueError("Motion profile identifiers must be non-empty.")
        numeric = (
            self.camera_zoom_max, self.drift_scale, self.sweep_speed_scale,
            self.light_intensity, self.grid_opacity, self.pitch_opacity,
            self.particle_density,
        )
        if not all(isfinite(value) and value >= 0 for value in numeric):
            raise ValueError("Motion controls must be finite and non-negative.")
        if not 1.0 <= self.camera_zoom_max <= 1.04:
            raise ValueError("Camera zoom must remain restrained.")
        if self.panel_direction not in {-1, 1}:
            raise ValueError("Panel direction must be -1 or 1.")


@dataclass(frozen=True, slots=True)
class MusicTheme:
    key: str
    mood: str
    asset_key: str
    target_bpm_min: int
    target_bpm_max: int
    energy: str
    base_gain: float
    duck_gain: float
    fade_in_ms: int
    fade_out_ms: int

    def __post_init__(self):
        if not all((self.key, self.mood, self.asset_key, self.energy)):
            raise ValueError("Music theme identifiers must be non-empty.")
        if not 60 <= self.target_bpm_min <= self.target_bpm_max <= 180:
            raise ValueError("Music target BPM range is invalid.")
        if not 0 < self.base_gain <= 1 or not 0 < self.duck_gain < 1:
            raise ValueError("Music gains must be normalized multipliers.")
        if not 0 <= self.fade_in_ms <= 2000 or not 0 <= self.fade_out_ms <= 3000:
            raise ValueError("Music fades are outside supported bounds.")


@dataclass(frozen=True, slots=True)
class FormatPresentationProfile:
    content_type: str
    visual: VisualTheme
    motion: MotionProfile
    music: MusicTheme

    def __post_init__(self):
        if not self.content_type:
            raise ValueError("Presentation content type must be non-empty.")


_PROFILES = (
    FormatPresentationProfile(
        "prediction_of_day",
        VisualTheme(
            "neon_analytics", "neon_data_pitch", "glass",
            (10, 27, 58), (17, 50, 86), (19, 45, 82), (31, 68, 112),
            (32, 226, 238), (190, 72, 246), (116, 246, 255),
            (249, 253, 255), (190, 216, 235), (38, 82, 119),
            (32, 226, 238), (190, 72, 246), (74, 222, 128), (255, 99, 119),
            (225, 251, 255), (4, 13, 31),
        ),
        MotionProfile("probability_pulse", "accent_sweep", "data_orbit", 1.018, 1.0, 1.0, 1.0, 0.22, 1.0, 1.0, 1),
        MusicTheme("electronic_technology", "electronic / technological / energetic", "prediction-stock-v1", 105, 115, "medium-high", 0.20, 0.30, 450, 900),
    ),
    FormatPresentationProfile(
        "match_preview",
        VisualTheme(
            "stadium_night", "stadium_floodlights", "stadium",
            (13, 55, 137), (5, 28, 78), (9, 42, 101), (30, 76, 151),
            (241, 190, 76), (91, 190, 247), (255, 220, 132),
            (255, 250, 232), (202, 221, 244), (70, 132, 205),
            (241, 190, 76), (91, 190, 247), (99, 203, 145), (218, 82, 96),
            (255, 239, 184), (3, 17, 52),
        ),
        MotionProfile("cinematic_spotlight", "pitch_reveal", "floodlight_reveal", 1.012, 0.58, 0.68, 1.35, 0.08, 0.85, 0.55, 1),
        MusicTheme("cinematic_anticipation", "cinematic / football anticipation", "match-preview-stock-v1", 95, 105, "medium", 0.19, 0.32, 650, 1200),
    ),
    FormatPresentationProfile(
        "stat_battle",
        VisualTheme(
            "comparison_lab", "analytical_split_grid", "frosted",
            (241, 247, 252), (222, 235, 247), (255, 255, 255), (230, 240, 249),
            (31, 88, 201), (239, 111, 72), (45, 113, 220),
            (18, 37, 62), (66, 87, 111), (177, 198, 218),
            (31, 88, 201), (239, 111, 72), (42, 143, 94), (196, 58, 74),
            (117, 165, 222), (86, 107, 130), True,
        ),
        MotionProfile("lateral_comparison", "panel_slide", "grid_calibration", 1.006, 0.34, 0.82, 0.45, 0.42, 0.0, 0.18, -1),
        MusicTheme("clean_data_groove", "clean technical / data groove", "stat-battle-stock-v1", 90, 100, "medium-low", 0.17, 0.34, 320, 750),
    ),
    FormatPresentationProfile(
        "post_match_recap",
        VisualTheme(
            "final_whistle_newsroom", "graphite_scoreboard", "scoreboard",
            (27, 29, 34), (45, 48, 55), (39, 42, 48), (58, 61, 69),
            (241, 234, 216), (185, 35, 57), (215, 53, 70),
            (248, 241, 222), (190, 194, 201), (91, 96, 106),
            (241, 234, 216), (159, 169, 181), (72, 166, 108), (204, 50, 70),
            (255, 245, 218), (8, 9, 12),
        ),
        MotionProfile("scoreboard_snap", "result_wipe", "final_whistle_ripple", 1.010, 0.46, 1.18, 0.72, 0.12, 0.30, 0.30, 1),
        MusicTheme("dark_sports_recap", "sports recap / newsroom / darker beat", "post-match-stock-v1", 85, 95, "medium", 0.19, 0.30, 420, 1100),
    ),
    FormatPresentationProfile(
        "weekend_radar",
        VisualTheme(
            "weekend_guide", "weekend_schedule_grid", "fixture_ticket",
            (7, 31, 30), (10, 47, 43), (14, 57, 51), (22, 76, 65),
            (190, 239, 48), (244, 235, 205), (255, 119, 37),
            (248, 247, 237), (207, 218, 202), (61, 108, 91),
            (190, 239, 48), (255, 119, 37), (76, 190, 116), (230, 74, 62),
            (220, 255, 112), (2, 13, 13),
        ),
        MotionProfile(
            "fixture_card_stack", "fixture_stack", "calendar_lock",
            1.008, 0.40, 1.05, 0.70, 0.30, 0.28, 0.24, 1,
        ),
        MusicTheme(
            "weekend_anticipation", "upbeat sports guide / weekend anticipation",
            "weekend-radar-stock-v1", 100, 110, "medium-high",
            0.18, 0.31, 380, 900,
        ),
    ),
    FormatPresentationProfile(
        "round_in_60",
        VisualTheme(
            "round_recap", "broadcast_scoreboard_grid", "broadcast",
            (7, 11, 13), (12, 24, 21), (14, 29, 25), (24, 46, 38),
            (43, 207, 119), (247, 184, 57), (242, 247, 243),
            (250, 253, 250), (188, 207, 196), (50, 91, 73),
            (43, 207, 119), (247, 184, 57), (72, 190, 116), (221, 67, 67),
            (235, 255, 244), (1, 5, 6),
        ),
        MotionProfile(
            "scoreboard_roll", "scoreboard_roll", "results_lockup",
            1.006, 0.30, 0.92, 0.58, 0.36, 0.24, 0.16, -1,
        ),
        MusicTheme(
            "sports_broadcast_recap", "sports broadcast / energetic factual recap",
            "round-in-60-stock-v1", 95, 110, "medium-high",
            0.18, 0.30, 360, 900,
        ),
    ),
)


if len({profile.content_type for profile in _PROFILES}) != len(_PROFILES):
    raise RuntimeError("Duplicate Magicscore presentation profile.")

PRESENTATION_PROFILES = MappingProxyType({profile.content_type: profile for profile in _PROFILES})


def get_presentation_profile(content_type):
    try:
        return PRESENTATION_PROFILES[content_type]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Unsupported presentation format: {content_type!r}.") from exc


def registered_presentation_profiles():
    return tuple(PRESENTATION_PROFILES.values())
