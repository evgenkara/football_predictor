"""Deterministic phrase-level ASS captions for vertical social video."""

from pathlib import Path

from PIL import ImageFont

from content_engine.audio.models import NarrationPlan


PLAY_RES_X = 1080
PLAY_RES_Y = 1920
CAPTION_MARGIN_V = 260
CAPTION_MAX_CHARS = 38
CAPTION_MAX_WIDTH_PX = PLAY_RES_X - 192
CAPTION_MAX_LINES = 2
CAPTION_FONT_SIZE = 52


class CaptionError(Exception):
    pass


def wrap_caption(
    text,
    *,
    max_chars=CAPTION_MAX_CHARS,
    max_width_px=CAPTION_MAX_WIDTH_PX,
    font=None,
):
    font = font or ImageFont.truetype("DejaVuSans-Bold.ttf", CAPTION_FONT_SIZE)
    words = text.split()
    fits = lambda value: (
        len(value) <= max_chars and font.getlength(value) <= max_width_px
    )
    if not words or any(not fits(word) for word in words):
        raise CaptionError("Caption cannot fit the configured two-line safe zone.")
    lines = [""]
    for word in words:
        candidate = f"{lines[-1]} {word}".strip()
        if fits(candidate):
            lines[-1] = candidate
        elif len(lines) < CAPTION_MAX_LINES:
            lines.append(word)
        else:
            raise CaptionError("Caption cannot fit the configured two-line safe zone.")
    return tuple(lines)


def ass_timestamp(milliseconds):
    if not isinstance(milliseconds, int) or isinstance(milliseconds, bool) or milliseconds < 0:
        raise CaptionError("ASS timestamps require non-negative integer milliseconds.")
    centiseconds = milliseconds // 10
    hours, remainder = divmod(centiseconds, 360_000)
    minutes, remainder = divmod(remainder, 6_000)
    seconds, centiseconds = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{centiseconds:02d}"


def _escape_ass(text):
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")


def render_ass(plan):
    if not isinstance(plan, NarrationPlan):
        raise CaptionError("NarrationPlan is required.")
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {PLAY_RES_X}
PlayResY: {PLAY_RES_Y}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Magicscore,DejaVu Sans,{CAPTION_FONT_SIZE},&H00FFFFFF,&H0000E8FF,&HCC07111F,&H3007111F,-1,0,0,0,100,100,0,0,3,4,0,2,96,96,{CAPTION_MARGIN_V},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    for cue in plan.cues:
        lines = wrap_caption(cue.caption_text)
        text = r"\N".join(_escape_ass(line) for line in lines)
        events.append(
            f"Dialogue: 0,{ass_timestamp(cue.start_ms)},{ass_timestamp(cue.end_ms)},"
            f"Magicscore,,0,0,0,,{text}"
        )
    return header + "\n".join(events) + "\n"


def write_ass(plan, output_path):
    output = Path(output_path)
    if output.suffix.lower() != ".ass":
        raise CaptionError("Caption sidecar must use .ass.")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_ass(plan), encoding="utf-8", newline="\n")
    return output
