"""Deterministic narration planning from content.v1 and the visual timeline."""

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from content_engine.audio.models import NarrationCue, NarrationPlan
from content_engine.models import CONTENT_PAYLOAD_VERSION, ContentItem
from content_engine.rendering.models import SceneType


class NarrationError(Exception):
    pass


class UnsupportedNarrationLanguage(NarrationError):
    pass


class NarrationDoesNotFit(NarrationError):
    pass


FORBIDDEN_LANGUAGE = (
    "guaranteed",
    "sure bet",
    "lock",
    "risk-free",
    "bet now",
    "bookmaker",
    "stake advice",
)
MONTHS = (
    "", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)
_PERCENT = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*%")
_ISO_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})")
_SPOKEN_DATE_TIME = re.compile(
    r"\b(" + "|".join(MONTHS[1:]) + r") (\d{1,2}) at (\d{2}):(\d{2}) (UTC|[A-Za-z ]+)"
)
_SPOKEN_ACRONYM = re.compile(r"\b[A-Z]{2,5}\b")
_CLOCK_WITH_ZONE = re.compile(r"^(\d+(?: \d{2})? (?:AM|PM))(?: .+)$")
_TOTAL_GOALS_LABEL = re.compile(r"^(Over|Under) (\d+(?:\.\d+)?) goals$", re.IGNORECASE)


def percentage_speech(value):
    percent = (Decimal(str(value)) * Decimal("100")).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    return f"{percent} percent"


def _ordinal(day):
    if 10 < day % 100 < 14:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def kickoff_speech(iso_timestamp, *, timezone_name="UTC"):
    if not isinstance(iso_timestamp, str) or not iso_timestamp.strip():
        raise NarrationError("Kickoff must be a non-empty ISO timestamp.")
    try:
        parsed = datetime.fromisoformat(iso_timestamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
        zone = ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise NarrationError("Kickoff and presentation timezone must be valid.") from exc
    local = parsed.astimezone(zone)
    hour = local.hour % 12 or 12
    minute = f" {local.minute:02d}" if local.minute else ""
    period = "AM" if local.hour < 12 else "PM"
    label = "UTC" if timezone_name == "UTC" else timezone_name.rsplit("/", 1)[-1].replace("_", " ")
    return f"{MONTHS[local.month]} {_ordinal(local.day)} at {hour}{minute} {period} {label}"


def normalize_speech_text(text):
    if not isinstance(text, str) or not text.strip():
        raise NarrationError("Narration text must be non-empty.")
    normalized = _PERCENT.sub(lambda match: f"{match.group(1)} percent", text)
    def natural_date_time(match):
        hour_24 = int(match.group(3))
        hour = hour_24 % 12 or 12
        minute = f" {match.group(4)}" if match.group(4) != "00" else ""
        period = "AM" if hour_24 < 12 else "PM"
        return (
            f"{match.group(1)} {_ordinal(int(match.group(2)))} at "
            f"{hour}{minute} {period} {match.group(5).strip()}"
        )
    normalized = _SPOKEN_DATE_TIME.sub(natural_date_time, normalized)
    normalized = normalized.replace("—", ",").replace("•", ",")
    normalized = re.sub(r"\s+", " ", normalized).strip()
    normalized = re.sub(r"\s+([,.;:!?])", r"\1", normalized)
    if _ISO_TIMESTAMP.search(normalized):
        raise NarrationError("Raw ISO timestamps are not valid narration text.")
    lowered = normalized.lower()
    if any(term in lowered for term in FORBIDDEN_LANGUAGE):
        raise NarrationError("Narration contains prohibited certainty or betting language.")
    return normalized


def pronunciation_text(text):
    """Return generic spoken forms without leaking phonetics into captions."""

    semantic = normalize_speech_text(text)
    return _SPOKEN_ACRONYM.sub(lambda match: " ".join(match.group(0)), semantic)


def _section_map(payload):
    narrative = payload.get("narrative")
    if not isinstance(narrative, dict) or not isinstance(narrative.get("sections"), list):
        raise NarrationError("content.v1 narrative sections are required.")
    mapped = {}
    for section in narrative["sections"]:
        if not isinstance(section, dict):
            raise NarrationError("Narrative sections must be objects.")
        kind, text = section.get("kind"), section.get("text")
        if isinstance(kind, str) and isinstance(text, str) and text.strip():
            mapped.setdefault(kind, text.strip())
    return mapped


def _signal_phrase(label, probability):
    """Compact one stored market/selection label and its stored probability."""

    if " — " in label:
        return f"{label.replace(' — ', ': ')}, {percentage_speech(probability)}."
    return f"{label}: {percentage_speech(probability)}."


def _compact_signal_speech(label, probability):
    total_goals = _TOTAL_GOALS_LABEL.fullmatch(label)
    if total_goals:
        return (
            f"{total_goals.group(1)} {total_goals.group(2)}: "
            f"{percentage_speech(probability)}."
        )
    return _signal_phrase(label, probability)


def _cue(scene, key, text, *, head_ms, tail_ms, caption_text=None):
    start_ms = scene.start_ms + head_ms
    allocated_end = scene.end_ms - tail_ms
    if allocated_end <= start_ms:
        raise NarrationDoesNotFit(f"Scene {scene.key!r} has no narration window.")
    caption = normalize_speech_text(caption_text if caption_text is not None else text)
    spoken = pronunciation_text(text)
    return NarrationCue(
        key=key,
        scene_key=scene.key,
        text=spoken,
        start_ms=start_ms,
        end_ms=allocated_end,
        max_audio_duration_ms=allocated_end - start_ms,
        caption_text=caption,
    )


def build_narration_plan(
    content_item, render_content, timeline, *, presentation_timezone="UTC"
):
    if not isinstance(content_item, ContentItem) or content_item.pk is None:
        raise NarrationError("A persisted ContentItem is required.")
    if content_item.language != "en":
        raise UnsupportedNarrationLanguage(
            f"FC-006 supports only English; got {content_item.language!r}."
        )
    payload = content_item.structured_payload
    if not isinstance(payload, dict) or payload.get("version") != CONTENT_PAYLOAD_VERSION:
        raise NarrationError("Narration requires content.v1.")
    sections = _section_map(payload)
    scenes = {scene.key: scene for scene in timeline.scenes}
    cues = []

    match_scene = scenes["match-title"]
    kickoff_time = kickoff_speech(
        render_content.match.kickoff_at, timezone_name=presentation_timezone
    ).split(" at ", 1)[1]
    match_caption = (
        f"{render_content.match.home_team} against {render_content.match.away_team}, "
        f"{kickoff_time}."
    )
    clock_match = _CLOCK_WITH_ZONE.fullmatch(kickoff_time)
    compact_kickoff = clock_match.group(1) if clock_match else kickoff_time
    match_text = (
        f"{render_content.match.home_team}, {render_content.match.away_team}. "
        f"{compact_kickoff}."
    )
    cues.append(
        _cue(
            match_scene, "match", match_text, head_ms=100, tail_ms=100,
            caption_text=match_caption,
        )
    )

    signal_scenes = [
        scene for scene in timeline.scenes
        if scene.scene_type in (SceneType.PRIMARY_SIGNAL, SceneType.SUPPORTING_SIGNAL)
    ]
    if signal_scenes:
        if not sections.get("primary_signal"):
            raise NarrationError("Prediction content requires its stored primary narrative section.")
        primary_signal = render_content.signals[0]
        primary_text = _compact_signal_speech(
            primary_signal.label, primary_signal.probability
        )
        primary_caption = _signal_phrase(
            primary_signal.label, primary_signal.probability
        )
        cues.append(
            _cue(
                signal_scenes[0], "primary", primary_text, head_ms=250, tail_ms=250,
                caption_text=primary_caption,
            )
        )
        for index, (scene, signal) in enumerate(
            zip(signal_scenes[1:], render_content.signals[1:]), start=1
        ):
            # The label and probability are exact stored content.v1 facts. The compact
            # connector keeps one phrase inside each accepted supporting-scene hold.
            text = _compact_signal_speech(signal.label, signal.probability)
            caption = _signal_phrase(signal.label, signal.probability)
            cues.append(
                _cue(
                    scene, f"supporting-{index}", text, head_ms=250, tail_ms=250,
                    caption_text=caption,
                )
            )
    else:
        context = sections.get("context")
        if not context:
            raise NarrationError("Match Preview requires its stored context section.")
        cues.append(
            _cue(scenes["match-context"], "context", context, head_ms=250, tail_ms=250)
        )

    cta_text = payload.get("cta", {}).get("text")
    if not isinstance(cta_text, str) or not cta_text.strip():
        raise NarrationError("content.v1 CTA text is required.")
    if cta_text.strip().lower().startswith("see the full match analysis"):
        cta_text = cta_text.strip()[8:]
        cta_text = cta_text[:1].upper() + cta_text[1:]
    cues.append(_cue(scenes["cta"], "cta", cta_text, head_ms=50, tail_ms=50))

    plan = NarrationPlan("en", timeline.duration_ms, tuple(cues))
    validate_narration_plan(plan, timeline)
    return plan


def validate_narration_plan(plan, timeline):
    previous_end = 0
    scene_by_key = {scene.key: scene for scene in timeline.scenes}
    for cue in plan.cues:
        scene = scene_by_key.get(cue.scene_key)
        if scene is None or not (scene.start_ms <= cue.start_ms < cue.end_ms <= scene.end_ms):
            raise NarrationDoesNotFit(f"Cue {cue.key!r} escapes its scene.")
        if cue.start_ms < previous_end:
            raise NarrationDoesNotFit("Narration cues overlap.")
        previous_end = cue.end_ms
    if previous_end > plan.timeline_duration_ms:
        raise NarrationDoesNotFit("Narration extends beyond the visual timeline.")
