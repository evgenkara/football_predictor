"""Single source of truth for FC-004 semantic visual tokens."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ColorTokens:
    background: tuple[int, int, int] = (8, 13, 25)
    surface: tuple[int, int, int] = (17, 25, 43)
    surface_elevated: tuple[int, int, int] = (27, 39, 61)
    text_primary: tuple[int, int, int] = (247, 249, 252)
    text_secondary: tuple[int, int, int] = (160, 174, 197)
    accent_primary: tuple[int, int, int] = (88, 228, 164)
    accent_secondary: tuple[int, int, int] = (91, 153, 255)
    success: tuple[int, int, int] = (74, 222, 128)
    warning: tuple[int, int, int] = (250, 190, 70)
    error: tuple[int, int, int] = (255, 99, 119)


COLORS = ColorTokens()
FRAME_WIDTH = 1080
FRAME_HEIGHT = 1920
FPS = 30
TOP_SAFE = 220
BOTTOM_SAFE = 260
SIDE_SAFE = 88
CONTENT_TOP = TOP_SAFE
CONTENT_BOTTOM = FRAME_HEIGHT - BOTTOM_SAFE
