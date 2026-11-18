"""Timed Russian speech/caption cues built from the validated visual timeline.

One cue lives inside each eligible scene. Never synthesize unverified match facts.
The baseline voice is a local diagnostic (eSpeak-ng ru), not approved for delivery.
"""

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from content_engine.audio.models import NarrationCue, NarrationPlan
from content_engine.rendering.models import SceneType


_SUPPORTED = {"match_preview", "prediction_of_day", "stat_battle", "post_match_recap"}
_METRIC_NAMES = {
    "points_per_match": "Очки за матч",
    "goals_scored_per_match": "Забитые голы",
    "goals_conceded_per_match": "Пропущенные голы",
    "win_rate": "Доля побед",
}


def _percentage(probability):
    return int((Decimal(str(probability)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _spoken_percent(probability):
    value = _percentage(probability)
    word = "процентов"
    if value % 100 not in (11, 12, 13, 14):
        word = {1: "процент", 2: "процента", 3: "процента", 4: "процента"}.get(
            value % 10, "процентов"
        )
    return f"{value} {word}"


def _validate_text(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Russian narration cues must have meaningful text.")
    if len(text) > 220 or any(ch in text for ch in "\r\n{}\\"):
        raise ValueError("Russian narration cue contains unsupported characters.")
    return text.strip()


def _cue(scene, text, caption, *, pad=200):
    start = scene.start_ms + pad
    end = scene.end_ms - pad
    if end <= start:
        raise ValueError("Scene is too short for Russian narration.")
    return NarrationCue(
        key=scene.key,
        scene_key=scene.key,
        text=_validate_text(text),
        start_ms=start,
        end_ms=end,
        max_audio_duration_ms=end - start,
        caption_text=_validate_text(caption),
    )


def russian_narration_plan(content_item, render_content, timeline, *, presentation_timezone="Europe/Kyiv"):
    if content_item.language != "ru" or render_content.language != "ru":
        raise ValueError("Russian narration requires a Russian ContentItem and RenderContent.")
    if content_item.content_type not in _SUPPORTED:
        raise ValueError("Russian narration is not yet supported for this content type.")
    # Date is derived only from the canonical UTC kickoff, never an LLM guess.
    start = datetime.fromisoformat(
        render_content.match.kickoff_at.replace("Z", "+00:00")
    ).astimezone(ZoneInfo(presentation_timezone))
    cues = []
    for scene in timeline.scenes:
        kind = scene.scene_type
        if kind == SceneType.BRAND_INTRO:
            continue
        if kind == SceneType.MATCH_TITLE:
            text = f"{render_content.match.home_team}. {render_content.match.away_team}."
            cue = _cue(scene, text, "Сегодняшний разбор Magicscore")
        elif kind == SceneType.MATCH_CONTEXT:
            text = f"Турнир {render_content.match.tournament}. Начало в {start:%H:%M} по Киеву."
            cue = _cue(scene, text, f"Начало {start:%d.%m %H:%M} • Киев")
        elif kind in {SceneType.PRIMARY_SIGNAL, SceneType.SUPPORTING_SIGNAL}:
            label = scene.headline
            value = _percentage(scene.probability)
            cue = _cue(
                scene,
                f"{label}. Вероятность {_spoken_percent(scene.probability)}.",
                f"{label}: {value}%",
            )
        elif kind == SceneType.STAT_COMPARISON:
            label = _METRIC_NAMES.get(scene.metric_key)
            if label is None:
                raise ValueError("Unsupported Russian comparison metric.")
            home = f"{scene.home_value:g}".replace(".", ",")
            away = f"{scene.away_value:g}".replace(".", ",")
            suffix = " процентов" if scene.value_unit == "percent" else ""
            cue = _cue(
                scene,
                f"{label}. {home} против {away}{suffix}.",
                f"{label}: {home} — {away}" + ("%" if suffix else ""),
            )
        elif kind == SceneType.FINAL_SCORE:
            cue = _cue(
                scene,
                f"Финальный счёт: {scene.home_score} — {scene.away_score}.",
                f"Финальный счёт: {scene.home_score}:{scene.away_score}",
            )
        elif kind == SceneType.REVIEW_SIGNAL:
            if scene.outcome_status not in {"correct", "incorrect"}:
                raise ValueError("Cannot narrate an unverified settled signal.")
            verdict = "Прогноз подтвердился." if scene.outcome_status == "correct" else "Прогноз не подтвердился."
            cue = _cue(scene, f"{scene.headline}. {verdict}", verdict)
        elif kind == SceneType.CTA:
            cue = _cue(scene, "Подробности на Магикскор.", "Magicscore.pro", pad=100)
        else:
            raise ValueError(f"Russian narration has no scene policy for {kind.value}.")
        cues.append(cue)
    if not cues:
        raise ValueError("Russian narration produced no cues.")
    plan = NarrationPlan("ru", timeline.duration_ms, tuple(cues))
    # Reuse the existing strict timeline overlap and scene gate.
    from content_engine.audio.narration import validate_narration_plan
    validate_narration_plan(plan, timeline)
    return plan
