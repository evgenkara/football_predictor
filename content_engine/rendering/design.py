"""Single source of truth for Magicscore semantic visual tokens."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ColorTokens:
    background: tuple[int, int, int] = (10, 27, 58)
    surface: tuple[int, int, int] = (19, 45, 82)
    surface_elevated: tuple[int, int, int] = (31, 68, 112)
    text_primary: tuple[int, int, int] = (249, 253, 255)
    text_secondary: tuple[int, int, int] = (190, 216, 235)
    accent_primary: tuple[int, int, int] = (32, 226, 238)
    accent_secondary: tuple[int, int, int] = (190, 72, 246)
    highlight: tuple[int, int, int] = (225, 251, 255)
    football_green: tuple[int, int, int] = (42, 170, 119)
    success: tuple[int, int, int] = (74, 222, 128)
    warning: tuple[int, int, int] = (250, 190, 70)
    error: tuple[int, int, int] = (255, 99, 119)
    grid: tuple[int, int, int] = (38, 82, 119)
    shadow: tuple[int, int, int] = (4, 13, 31)


@dataclass(frozen=True, slots=True)
class TypographyTokens:
    brand: int = 112
    eyebrow: int = 32
    headline: int = 86
    team: int = 94
    probability: int = 154
    metric: int = 34
    supporting: int = 76
    body: int = 40
    cta: int = 82
    footer: int = 24


COLORS = ColorTokens()
TYPOGRAPHY = TypographyTokens()
FRAME_WIDTH = 1080
FRAME_HEIGHT = 1920
FPS = 30
TOP_SAFE = 220
BOTTOM_SAFE = 260
SIDE_SAFE = 88
CONTENT_TOP = TOP_SAFE
CONTENT_BOTTOM = FRAME_HEIGHT - BOTTOM_SAFE

# FC-005C semantic effect-intensity tokens. Frame composition consumes these
# names rather than embedding unrelated motion magnitudes throughout frames.py.
PARALLAX_BACKGROUND_PX = 12.0
PARALLAX_GRID_PX = 18.0
PARALLAX_SURFACE_PX = 6.0
PARALLAX_CREST_PX = 4.0
PARALLAX_TEXT_PX = 1.5
CREST_BREATHE_SCALE = 1.015
LIGHT_SWEEP_MS = 900
TACTICAL_DOT_OPACITY = 0.24
CAMERA_ZOOM_MAX = 1.018
