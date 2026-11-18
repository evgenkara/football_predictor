"""Reuse the September FC-005C premium renderer on the current football models.

No legacy content_engine migrations. Natural Russian audio is mandatory for a
finished MP4. A separately watermarked silent visual preview is permitted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import wave

from content_engine.assets.models import RenderAssetBundle, RenderCrestAsset
from content_engine.audio.captions import write_ass
from content_engine.audio.models import NarrationCue, NarrationPlan
from content_engine.audio.music import mix_voice_and_music
from content_engine.audio.stock import (
    load_stock_music_registry, prepare_stock_music_bed,
)
from content_engine.presentation import get_presentation_profile
from content_engine.rendering.ffmpeg import encode_frame_sequence, probe_video
from content_engine.rendering.frames import render_timeline_frames
from content_engine.rendering.models import Scene, SceneType, Timeline

from football.editorial_video import EditorialMediaError, VideoStory


DURATIONS_MS = (3000, 5000, 7500, 7500, 4000)  # 27.0 seconds at 30 fps
VERSION = "fc005c-native-ru-v2"
PROFILES = {
    "result": "post_match_recap",
    "prediction": "prediction_of_day",
    "form": "stat_battle",
}


def _make_scene(story, index, start_ms, duration_ms):
    sections = story.scenes
    base = dict(start_ms=start_ms, duration_ms=duration_ms)
    if index == 0:
        return Scene(
            key="brand", scene_type=SceneType.BRAND_INTRO,
            eyebrow="MAGICSCORE", headline=sections[0].eyebrow,
            **base,
        )
    if index == 1:
        return Scene(
            key="fixture", scene_type=SceneType.MATCH_TITLE,
            eyebrow=story.tournament.upper(),
            headline=f"{story.home_team}\nVS\n{story.away_team}",
            body=story.tournament, **base,
        )
    if index == 4:
        return Scene(
            key="end", scene_type=SceneType.CTA,
            eyebrow="MAGICSCORE", headline=sections[-1].headline,
            body="Magicscore.pro", **base,
        )
    item = sections[index - 1]
    if story.topic == "prediction" and index == 3:
        if item.probability is None or not 0 <= item.probability <= 1:
            raise EditorialMediaError("A frozen probability is required for signal animation.")
        return Scene(
            key="main-signal", scene_type=SceneType.PRIMARY_SIGNAL,
            eyebrow="МОДЕЛЬ MAGICSCORE", headline=item.detail,
            body="ВЕРОЯТНОСТЬ", probability=item.probability,
            crest_role="both", **base,
        )
    if story.topic == "result" and index == 2:
        result = story.provenance.get("result")
        if not isinstance(result, dict) or not all(
            isinstance(result.get(x), int) and result[x] >= 0 for x in ("home", "away")
        ):
            raise EditorialMediaError("Final score requires canonical match provenance.")
        return Scene(
            key="final-score", scene_type=SceneType.FINAL_SCORE,
            eyebrow="ФИНАЛЬНЫЙ СВИСТОК",
            headline=f"{story.home_team}\n{result['home']}:{result['away']}\n{story.away_team}",
            body="МАТЧ ЗАВЕРШЁН", home_score=result["home"],
            away_score=result["away"], **base,
        )
    if story.topic == "form" and index == 3:
        form = story.provenance.get("form")
        if not isinstance(form, dict):
            raise EditorialMediaError("Stat comparison requires checked form provenance.")
        home, away = form.get("home"), form.get("away")
        if not isinstance(home, dict) or not isinstance(away, dict):
            raise EditorialMediaError("Stat provenance is incomplete.")
        a, z = home.get("points_per_match"), away.get("points_per_match")
        if not all(isinstance(v, (int, float)) and 0 <= v <= 3 for v in (a, z)):
            raise EditorialMediaError("Points per match are not source-validated.")
        return Scene(
            key="points", scene_type=SceneType.STAT_COMPARISON,
            eyebrow="ФОРМА КОМАНД", headline="ОЧКИ ЗА МАТЧ",
            body="СРЕДНИЙ ПОКАЗАТЕЛЬ", metric_key="points_per_match",
            metric_label="ОЧКИ ЗА МАТЧ", home_value=float(a),
            away_value=float(z), value_unit="decimal", **base,
        )
    return Scene(
        key=f"fact-{index}", scene_type=SceneType.MATCH_CONTEXT,
        eyebrow=item.eyebrow, headline=item.headline, body=item.detail, **base,
    )


def premium_timeline(story):
    if not isinstance(story, VideoStory) or story.topic not in PROFILES:
        raise EditorialMediaError("A supported factual football story is required.")
    if len(story.scenes) != 4:
        raise EditorialMediaError("Premium v2 requires fixture, two facts and CTA.")
    scenes, start = [], 0
    for i, duration in enumerate(DURATIONS_MS):
        scenes.append(_make_scene(story, i, start, duration))
        start += duration
    timeline = Timeline(tuple(scenes))
    if timeline.duration_ms != 27_000:
        raise EditorialMediaError("Premium timeline must last exactly 27 seconds.")
    return timeline


def _run(args, *, cwd, timeout):
    try:
        proc = subprocess.run(
            args, cwd=cwd, capture_output=True, text=True,
            check=False, timeout=timeout, shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EditorialMediaError("Local media worker failed or timed out.") from exc
    if proc.returncode:
        raise EditorialMediaError(
            f"Local media worker failed: {(proc.stderr or '')[-250:]}"
        )


def _digest(path):
    h = sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _narration_texts(story):
    # One narration cue per 27-second scene; no AI-written/fabricated facts.
    return (
        f"Магикскор. {story.scenes[0].eyebrow}.",
        story.scenes[0].speech,
        story.scenes[1].speech,
        story.scenes[2].speech,
        story.scenes[3].speech,
    )


def _write_voice(texts, *, workspace, tts_python, timeout):
    if not tts_python:
        raise EditorialMediaError(
            "Natural Russian speech is mandatory: set MAGICSCORE_RU_TTS_PYTHON "
            "to the Python interpreter with Chatterbox Multilingual V3."
        )
    python = Path(tts_python).expanduser().resolve()
    if not python.is_file():
        raise EditorialMediaError("Configured Russian TTS interpreter does not exist.")
    request = workspace / "tts.json"
    request.write_text(json.dumps({"language": "ru", "texts": texts}, ensure_ascii=False), encoding="utf-8")
    out = workspace / "speech"
    out.mkdir()
    env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    try:
        done = subprocess.run(
            [str(python), "-I", str(Path(__file__).resolve().parents[1] /
             "tools/chatterbox_ru_v3_worker.py"), str(request), str(out)],
            cwd=workspace, env=env, capture_output=True, text=True,
            timeout=timeout, check=False, shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EditorialMediaError("Local Chatterbox V3 worker failed or timed out.") from exc
    if done.returncode:
        raise EditorialMediaError(
            "Chatterbox Russian voice generation failed (no robot fallback): "
            + (done.stderr or "")[-250:]
        )
    wavs = tuple(out / f"cue-{i:02d}.wav" for i in range(len(texts)))
    if any(not path.is_file() for path in wavs):
        raise EditorialMediaError("Chatterbox worker did not create every narration cue.")
    return wavs


def _compose_voice(wavs, texts, timeline, workspace):
    """Fit neural cues into fixed scene holds without time-stretching speech."""
    sample_rate = 48_000
    output = workspace / "voice.wav"
    cue_specs = []
    with wave.open(str(output), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(sample_rate)
        frames_written = 0
        for scene, wav, text in zip(timeline.scenes, wavs, texts):
            converted = workspace / f"converted-{scene.key}.wav"
            _run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-i", str(wav), "-ar", "48000", "-ac", "1",
                "-c:a", "pcm_s16le", str(converted),
            ], cwd=workspace, timeout=30)
            with wave.open(str(converted), "rb") as w:
                if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, sample_rate):
                    raise EditorialMediaError("Neural voice is not valid PCM16 mono.")
                samples = w.readframes(w.getnframes())
                audible_frames = w.getnframes()
            total_scene_frames = scene.duration_ms * sample_rate // 1000
            padding_frames = sample_rate * 180 // 1000
            if audible_frames > total_scene_frames - 2 * padding_frames:
                raise EditorialMediaError(
                    f"Natural voice does not fit {scene.key}; edit script, never accelerate it."
                )
            target.writeframes(b"\x00\x00" * padding_frames)
            target.writeframes(samples)
            target.writeframes(
                b"\x00\x00" * (total_scene_frames - padding_frames - audible_frames)
            )
            start = scene.start_ms + 180
            end = start + round(audible_frames * 1000 / sample_rate)
            cue_specs.append((scene.key, text, start, end, scene.duration_ms))
            frames_written += total_scene_frames
    if frames_written != timeline.duration_ms * sample_rate // 1000:
        raise EditorialMediaError("Assembled voice differs from visual timeline.")
    return output, tuple(cue_specs)


def _subtitles(cues, timeline, workspace):
    # Segment long narration into readable short captions while preserving words.
    from content_engine.audio.captions import wrap_caption
    result = []
    for key, words_text, start, end, _ in cues:
        words = words_text.split()
        segments, current = [], []
        for word in words:
            candidate = " ".join(current + [word])
            try:
                wrap_caption(candidate)
            except Exception:
                if not current:
                    raise EditorialMediaError("Single Russian word cannot fit subtitles.")
                segments.append(" ".join(current))
                current = [word]
            else:
                current.append(word)
        if current:
            segments.append(" ".join(current))
        if not segments:
            continue
        remaining, point = end - start, start
        weights = [len(text) for text in segments]
        total = sum(weights)
        for index, sentence in enumerate(segments):
            next_point = end if index == len(segments) - 1 else (
                point + round(remaining * weights[index] / sum(weights[index:]))
            )
            if next_point <= point:
                raise EditorialMediaError("Subtitles cannot fit a positive duration.")
            result.append(NarrationCue(
                key=f"{key}-{index}", scene_key=key, text=sentence,
                caption_text=sentence, start_ms=point, end_ms=next_point,
                max_audio_duration_ms=next_point - point,
            ))
            point = next_point
    subtitle_path = workspace / "captions.ass"
    write_ass(NarrationPlan("ru", timeline.duration_ms, tuple(result)), subtitle_path)
    return subtitle_path


def _mix_approved_music(voice_path, cues, story, workspace, root):
    profile = get_presentation_profile(PROFILES[story.topic])
    manifest = root / "artifacts/content/music/approved/manifest.json"
    registry = load_stock_music_registry(manifest)
    asset = registry.get_approved(profile.music, content_type=PROFILES[story.topic])
    bed = prepare_stock_music_bed(
        asset, profile.music, asset_root=root,
        duration_ms=27_000, output_path=workspace / "music.wav",
    )
    from content_engine.audio.models import NarrationCue
    timeline_cues = tuple(
        NarrationCue(
            key=key, scene_key=key, text=text,
            caption_text=text[:50],
            start_ms=start, end_ms=end,
            max_audio_duration_ms=hold,
        )
        for key, text, start, end, hold in cues
    )
    mixed = mix_voice_and_music(
        voice_path, bed, timeline_cues, workspace / "mix.wav", theme=profile.music
    )
    if mixed.clipped_samples or mixed.peak >= 1.0:
        raise EditorialMediaError("Audio mix failed the zero-clipping gate.")
    return mixed.path, asset


def _assets(story, workspace):
    # Synthetic demo crests are original geometries. Real logos are never fabricated.
    if not story.provenance.get("synthetic_demo"):
        return None
    from PIL import Image, ImageDraw
    assets = []
    for i, color in enumerate(((55, 213, 227), (246, 182, 79))):
        path = workspace / f"fictional-crest-{i}.png"
        canvas = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        draw.ellipse((20, 20, 280, 280), fill=(*color, 245), outline=(255, 255, 255, 255), width=9)
        draw.polygon(((150, 52), (226, 230), (74, 230)), fill=(21, 37, 61, 255))
        canvas.save(path, "PNG")
        assets.append(RenderCrestAsset(path, _digest(path)))
    return RenderAssetBundle(*assets)


def render_premium_story(story, *, output_root, visual_only=False,
                         tts_python=None, timeout=1200):
    if story.platform not in {"youtube", "facebook", "instagram"}:
        raise EditorialMediaError("Unexpected editorial video destination.")
    if not all(shutil.which(s) for s in ("ffmpeg", "ffprobe")):
        raise EditorialMediaError("FFmpeg and ffprobe are required.")
    timeline = premium_timeline(story)
    root = Path(output_root).resolve()
    if not visual_only:
        selected_python = tts_python or os.environ.get("MAGICSCORE_RU_TTS_PYTHON")
        if not selected_python or not Path(selected_python).expanduser().is_file():
            raise EditorialMediaError(
                "Natural Russian voice is required; specify --tts-python or "
                "MAGICSCORE_RU_TTS_PYTHON. eSpeak fallback is disabled."
            )
        if not (root / "artifacts/content/music/approved/manifest.json").is_file():
            raise EditorialMediaError(
                "Approved licensed music manifest is required for neural MP4."
            )
    video_hash = sha256(json.dumps({
        "version": VERSION, "visual_only": visual_only,
        "platform": story.platform, "slot": story.slot,
        "match_id": story.match_id, "scenes": [
            {"speech": s.speech, "headline": s.headline, "detail": s.detail,
             "probability": s.probability} for s in story.scenes
        ], "provenance": story.provenance,
    }, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    directory = root / "artifacts/content/premium" / datetime.fromisoformat(
        story.kickoff_utc.replace("Z", "+00:00")
    ).strftime("%Y/%m")
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{story.platform}-{story.slot}-m{story.match_id}-{video_hash}"
    final = directory / (stem + ("-visual.mp4" if visual_only else ".mp4"))
    manifest = directory / (stem + ".json")
    if final.exists() or manifest.exists():
        if not final.is_file() or not manifest.is_file():
            raise EditorialMediaError("Partial artifact exists; refusing overwrite.")
        report = json.loads(manifest.read_text(encoding="utf-8"))
        if report.get("sha256") != _digest(final):
            raise EditorialMediaError("Existing MP4 SHA-256 mismatch.")
        return report
    with tempfile.TemporaryDirectory(prefix=".premium-", dir=directory) as tmp:
        work = Path(tmp)
        assets = _assets(story, work)
        profile = get_presentation_profile(PROFILES[story.topic])
        frames = render_timeline_frames(
            timeline, work / "frames", fps=30,
            assets=assets, presentation_profile=profile,
        )
        silent = work / "silent.mp4"
        encode_frame_sequence(frames, silent, fps=30, timeout=timeout)
        if visual_only:
            output = silent
            license_meta = None
        else:
            texts = _narration_texts(story)
            wavs = _write_voice(
                texts, workspace=work,
                tts_python=tts_python or os.environ.get("MAGICSCORE_RU_TTS_PYTHON"),
                timeout=timeout,
            )
            voice, cues = _compose_voice(wavs, texts, timeline, work)
            subtitles = _subtitles(cues, timeline, work)
            mixed, music_asset = _mix_approved_music(voice, cues, story, work, root)
            license_meta = {
                "track": music_asset.title, "author": music_asset.author,
                "license": music_asset.license_name, "sha256": music_asset.sha256,
            }
            output = work / "final.mp4"
            _run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-i", str(silent), "-i", str(mixed),
                "-vf", f"ass={subtitles.name}", "-map", "0:v", "-map", "1:a",
                "-c:v", "libx264", "-preset", "medium", "-crf", "19",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                "-t", "27", "-movflags", "+faststart", str(output),
            ], cwd=work, timeout=timeout)
        info = probe_video(output)
        if (
            info.width != 1080 or info.height != 1920 or
            info.codec != "h264" or abs(info.fps - 30) > 0.01 or
            abs(info.duration_ms - 27_000) > 40 or
            info.audio_stream_count != (0 if visual_only else 1)
        ):
            raise EditorialMediaError("Premium MP4 did not satisfy the media gate.")
        digest = _digest(output)
        report = {
            "format": VERSION, "video_path": str(final.relative_to(root)),
            "sha256": digest, "duration_ms": info.duration_ms,
            "visual_profile": profile.visual.key,
            "motion_profile": profile.motion.key,
            "audio": "none:visual_preview" if visual_only else "chatterbox-multilingual-v3:ru",
            "approved_music": license_meta,
            "publication_eligible": False,
            "match_id": story.match_id, "source_provenance": story.provenance,
            "human_review_required": True,
        }
        draft = work / "manifest.json"
        draft.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(output, final)
        os.replace(draft, manifest)
        return report
