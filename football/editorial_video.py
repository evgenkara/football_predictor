"""Self-contained local vertical-video compositor for the active Magicscore models.

No network, no external clips, no publication; eSpeak-ng ru is diagnostic.
"""

import hashlib
import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
import shutil
import subprocess
import tempfile
import wave

from PIL import Image, ImageDraw, ImageFont


WIDTH, HEIGHT, FPS = 1080, 1920, 30
VERSION = "native-ru-video.v1"
FONT_FILES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/ubuntu/UbuntuSans-Bold.ttf",
)
COLORS = {
    "result": (255, 188, 66),
    "prediction": (58, 223, 223),
    "form": (156, 245, 112),
}


class EditorialMediaError(Exception):
    pass


@dataclass(frozen=True)
class VideoScene:
    eyebrow: str
    headline: str
    detail: str
    speech: str
    probability: float | None = None


@dataclass(frozen=True)
class VideoStory:
    platform: str
    slot: str
    topic: str
    match_id: int
    tournament_id: int
    tournament: str
    home_team: str
    away_team: str
    kickoff_utc: str
    provenance: dict
    scenes: tuple[VideoScene, ...]


def _font(size):
    path = next((value for value in FONT_FILES if Path(value).is_file()), None)
    if not path:
        raise EditorialMediaError("DejaVu/Ubuntu font is unavailable.")
    return ImageFont.truetype(path, size)


def _wrap(draw, text, font, limit):
    lines = []
    for paragraph in text.splitlines():
        line = ""
        for word in paragraph.split():
            combined = (line + " " + word).strip()
            if draw.textlength(combined, font=font) <= limit:
                line = combined
                continue
            if line:
                lines.append(line)
                line = word
            else:
                line = word
            if draw.textlength(line, font=font) > limit:
                raise EditorialMediaError("A football name cannot fit the safe area.")
        if line:
            lines.append(line)
    return lines


def _fitted(draw, text, *, max_size, min_size, max_lines, max_width):
    for size in range(max_size, min_size - 1, -2):
        font = _font(size)
        try:
            lines = _wrap(draw, text, font, max_width)
        except EditorialMediaError:
            continue
        if 1 <= len(lines) <= max_lines:
            return font, lines
    raise EditorialMediaError("Too much text for vertical composition.")


def _center_lines(draw, lines, font, *, center_y, color, spacing=20):
    line_height = font.getbbox("Аg")[3] - font.getbbox("Аg")[1]
    height = len(lines) * line_height + (len(lines) - 1) * spacing
    for index, line in enumerate(lines):
        width = draw.textlength(line, font=font)
        draw.text(
            ((WIDTH - width) / 2, center_y - height / 2 + index * (line_height + spacing)),
            line, font=font, fill=color,
        )


def draw_scene(scene, story, index, output):
    if scene.probability is not None and not 0 <= scene.probability <= 1:
        raise EditorialMediaError("Model probability is outside the valid interval.")
    accent = COLORS[story.topic]
    image = Image.new("RGB", (WIDTH, HEIGHT), (10, 17, 30))
    draw = ImageDraw.Draw(image)
    for row in range(HEIGHT):
        ratio = row / (HEIGHT - 1)
        shade = (int(13 + 13 * ratio), int(27 + 19 * ratio), int(47 + 21 * ratio))
        draw.line((0, row, WIDTH, row), fill=shade)
    for x in range(70, WIDTH, 140):
        draw.line((x, 0, x + 270, HEIGHT), fill=(29, 56, 73), width=2)
    draw.rounded_rectangle((58, 200, WIDTH - 58, 1610), radius=44, fill=(18, 36, 55))
    draw.rounded_rectangle((58, 200, WIDTH - 58, 215), radius=7, fill=accent)
    brand = _font(48)
    draw.text((90, 100), "MAGICSCORE", font=brand, fill=(245, 250, 253))
    draw.text((90, 270), scene.eyebrow.upper(), font=_font(34), fill=accent)
    main_font, headline = _fitted(
        draw, scene.headline, max_size=86, min_size=40, max_lines=5, max_width=850
    )
    _center_lines(draw, headline, main_font, center_y=760, color=(250, 253, 255))
    detail_font, detail_lines = _fitted(
        draw, scene.detail, max_size=52, min_size=30, max_lines=5, max_width=840
    )
    _center_lines(draw, detail_lines, detail_font, center_y=1200, color=(198, 224, 236))
    if scene.probability is not None:
        left, right = 150, WIDTH - 150
        draw.rounded_rectangle((left, 1455, right, 1484), radius=14, fill=(57, 79, 99))
        progress = max(left, round(left + (right-left)*scene.probability))
        if progress > left:
            draw.rounded_rectangle((left, 1455, progress, 1484), radius=14, fill=accent)
    footer = f"{story.tournament} · {index + 1}/{len(story.scenes)}"
    footer_font, footer_lines = _fitted(
        draw, footer, max_size=32, min_size=22, max_lines=2, max_width=860
    )
    _center_lines(draw, footer_lines, footer_font, center_y=1708, color=(151, 182, 200))
    draw.text((90, 1815), "MAGICSCORE.PRO", font=_font(29), fill=accent)
    image.save(output, "PNG", optimize=False)


def _run(args, *, cwd, timeout):
    try:
        completed = subprocess.run(
            args, cwd=cwd, capture_output=True, text=True,
            check=False, timeout=timeout, shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EditorialMediaError("Local media subprocess failed or timed out.") from exc
    if completed.returncode:
        raise EditorialMediaError(
            "Local media subprocess failed: " + (completed.stderr or "")[-300:]
        )


def _srt_time(frames, rate):
    ms = round(frames * 1000 / rate)
    h, remainder = divmod(ms, 3_600_000)
    m, remainder = divmod(remainder, 60_000)
    s, milli = divmod(remainder, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{milli:03d}"


def _voice_and_subtitles(story, workspace):
    wavs = []
    for i, scene in enumerate(story.scenes):
        if not scene.speech.strip() or len(scene.speech) > 220:
            raise EditorialMediaError("Narration line is empty or too long.")
        wav = workspace / f"speech{i:02d}.wav"
        _run(
            ["espeak-ng", "-v", "ru", "-s", "165", "-w", str(wav), "--", scene.speech],
            cwd=workspace, timeout=45,
        )
        wavs.append(wav)
    output = workspace / "narration.wav"
    subtitles, durations = [], []
    with wave.open(str(wavs[0]), "rb") as example:
        base_params = example.getparams()
    if base_params.nchannels != 1 or base_params.sampwidth != 2:
        raise EditorialMediaError("Russian voice must be mono PCM16.")
    rate = base_params.framerate
    leading = round(rate * 0.20)
    padding = round(rate * 0.55)
    clock = 0
    with wave.open(str(output), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(rate)
        for index, (scene, wav) in enumerate(zip(story.scenes, wavs)):
            extra = leading if index == 0 else 0
            target.writeframes(b"\x00\x00" * extra)
            clock += extra
            with wave.open(str(wav), "rb") as source:
                params = source.getparams()
                if (
                    params.nchannels != 1 or params.sampwidth != 2
                    or params.framerate != rate or params.comptype != "NONE"
                ):
                    raise EditorialMediaError("Inconsistent eSpeak voice formats.")
                speech_frames = source.getnframes()
                target.writeframes(source.readframes(speech_frames))
            # Original speech is the exact caption text, without guessed alignment.
            subtitles.append(
                f"{index + 1}\n{_srt_time(clock, rate)} --> "
                f"{_srt_time(clock + speech_frames, rate)}\n{scene.speech}\n"
            )
            clock += speech_frames
            target.writeframes(b"\x00\x00" * padding)
            clock += padding
            durations.append((extra + speech_frames + padding) / rate)
    total = clock / rate
    if not (4 <= total <= 60):
        raise EditorialMediaError("Narration is outside the 4..60 second limit.")
    (workspace / "captions.srt").write_text("\n".join(subtitles), encoding="utf-8")
    return output, durations, total


def _verify_mp4(path, workspace):
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_name,width,height:format=duration",
         "-of", "json", str(path)],
        cwd=workspace, capture_output=True, text=True, timeout=30, check=False,
    )
    if probe.returncode:
        raise EditorialMediaError("FFprobe cannot verify the MP4.")
    data = json.loads(probe.stdout)
    video = next((s for s in data.get("streams", []) if s.get("codec_name") == "h264"), None)
    audio = next((s for s in data.get("streams", []) if s.get("codec_name") == "aac"), None)
    duration = float(data.get("format", {}).get("duration", 0))
    if not video or (video.get("width"), video.get("height")) != (WIDTH, HEIGHT) or not audio or not 4 <= duration <= 61:
        raise EditorialMediaError("Video codec, audio, dimensions or duration are invalid.")
    return duration


def _hash_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def render_story(story, *, output_root):
    if story.platform not in {"youtube", "facebook", "instagram"}:
        raise EditorialMediaError("Unsupported video platform.")
    if story.topic not in COLORS or not 3 <= len(story.scenes) <= 5:
        raise EditorialMediaError("Story needs 3..5 supported factual scenes.")
    if any(not shutil.which(binary) for binary in ("ffmpeg", "ffprobe", "espeak-ng")):
        raise EditorialMediaError("ffmpeg, ffprobe and espeak-ng must be installed locally.")
    payload = asdict(story)
    serialized = json.dumps(
        {"version": VERSION, "story": payload}, sort_keys=True, ensure_ascii=False
    ).encode()
    story_sha = hashlib.sha256(serialized).hexdigest()
    kickoff = datetime.fromisoformat(story.kickoff_utc.replace("Z", "+00:00"))
    if kickoff.tzinfo is None or story.match_id <= 0:
        raise EditorialMediaError("Canonical match identity is invalid.")
    directory = Path(output_root).resolve() / "artifacts/content/native" / kickoff.strftime("%Y/%m")
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{story.platform}-{story.slot}-m{story.match_id}-{story_sha[:16]}"
    mp4 = directory / f"{stem}.mp4"
    manifest = directory / f"{stem}.json"
    if mp4.exists() or manifest.exists():
        if not mp4.is_file() or not manifest.is_file():
            raise EditorialMediaError("Existing partial artifact cannot be overwritten.")
        saved = json.loads(manifest.read_text(encoding="utf-8"))
        if saved.get("story_sha256") != story_sha or saved.get("video_sha256") != _hash_file(mp4):
            raise EditorialMediaError("Existing artifact provenance mismatch.")
        return saved

    with tempfile.TemporaryDirectory(prefix=".native-video-", dir=directory) as temporary:
        work = Path(temporary)
        for index, scene in enumerate(story.scenes):
            draw_scene(scene, story, index, work / f"slide{index:02d}.png")
        voice, durations, total = _voice_and_subtitles(story, work)
        seq = []
        for index, duration in enumerate(durations):
            seq.extend((f"file 'slide{index:02d}.png'", f"duration {duration:.6f}"))
        seq.append(f"file 'slide{len(story.scenes)-1:02d}.png'")
        (work / "timeline.txt").write_text("\n".join(seq) + "\n", encoding="utf-8")
        filters = (
            "fps=30,format=yuv420p,"
            "subtitles=captions.srt:force_style="
            "'FontName=DejaVu Sans,FontSize=50,Outline=3,Alignment=2,MarginV=180'"
        )
        candidate = work / "candidate.mp4"
        _run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-safe", "0", "-f", "concat", "-i", "timeline.txt",
            "-i", str(voice), "-vf", filters, "-t", f"{total:.4f}",
            "-r", "30", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
            str(candidate),
        ], cwd=work, timeout=600)
        measured = _verify_mp4(candidate, work)
        digest = _hash_file(candidate)
        report = {
            "version": VERSION,
            "match_id": story.match_id,
            "platform": story.platform,
            "slot": story.slot,
            "topic": story.topic,
            "story_sha256": story_sha,
            "video_sha256": digest,
            "duration_seconds": round(measured, 3),
            "path": str(mp4.relative_to(Path(output_root).resolve())),
            "publication_eligible": False,
            "voice": "espeak-ng:ru (diagnostic)",
            "licensed_third_party_video": False,
            "provenance": payload["provenance"],
            "scenes": list(payload["scenes"]),
        }
        transient = work / "manifest.json"
        transient.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(candidate, mp4)
        os.replace(transient, manifest)
        return report
