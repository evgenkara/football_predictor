"""Swappable local-only TTS boundary and deterministic test backend."""

from pathlib import Path
import shutil
import subprocess
from typing import Protocol, runtime_checkable
import wave

from content_engine.audio.models import NarrationPlan, VoiceConfig
from content_engine.audio.narration import NarrationDoesNotFit


class TtsError(Exception):
    pass


@runtime_checkable
class TtsBackend(Protocol):
    name: str
    version: str
    supports_rate_adjustment: bool

    def synthesize(self, text, *, output_path, voice, speaking_rate): ...


def wav_duration_ms(path):
    try:
        with wave.open(str(path), "rb") as source:
            if source.getframerate() <= 0 or source.getnframes() <= 0:
                raise TtsError("TTS WAV must contain positive-duration audio.")
            return round(source.getnframes() * 1000 / source.getframerate())
    except (OSError, EOFError, wave.Error) as exc:
        raise TtsError("TTS backend did not produce a readable WAV file.") from exc


class EspeakNgBackend:
    name = "espeak-ng"
    supports_rate_adjustment = True

    def __init__(self, binary="espeak-ng"):
        resolved = shutil.which(binary)
        if not resolved:
            raise TtsError("Local espeak-ng is unavailable.")
        self.binary = resolved
        result = subprocess.run(
            [self.binary, "--version"], capture_output=True, text=True,
            timeout=10, check=False, shell=False,
        )
        if result.returncode:
            raise TtsError("Local espeak-ng version inspection failed.")
        first_line = (result.stdout or result.stderr).strip().splitlines()[0]
        self.version = first_line.replace("eSpeak NG text-to-speech:", "").strip().split()[0]

    def synthesize(self, text, *, output_path, voice, speaking_rate):
        if "://" in str(output_path).lower():
            raise TtsError("TTS output must be a local WAV path.")
        output = Path(output_path).resolve()
        if output.suffix.lower() != ".wav":
            raise TtsError("TTS output must be a local WAV path.")
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists():
            output.unlink()
        try:
            result = subprocess.run(
                [
                    self.binary, "-v", voice, "-s", str(speaking_rate),
                    "-w", str(output), "--", text,
                ],
                capture_output=True, text=True, timeout=30, check=False, shell=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TtsError("Local espeak-ng synthesis failed.") from exc
        if result.returncode or not output.is_file() or output.stat().st_size == 0:
            raise TtsError("Local espeak-ng did not produce audio.")
        return output


class DeterministicFakeTtsBackend:
    """TEST ONLY: predictable silence WAVs, never a production narration voice."""

    name = "fake-test-tts"
    version = "1"
    supports_rate_adjustment = True

    def __init__(self, *, milliseconds_per_word=120, fixed_duration_ms=None):
        self.milliseconds_per_word = milliseconds_per_word
        self.fixed_duration_ms = fixed_duration_ms
        self.calls = []

    def synthesize(self, text, *, output_path, voice, speaking_rate):
        if "://" in str(output_path).lower():
            raise TtsError("Fake TTS output must be a local WAV path.")
        output = Path(output_path).resolve()
        if output.suffix.lower() != ".wav":
            raise TtsError("Fake TTS output must be a local WAV path.")
        self.calls.append((text, output, voice, speaking_rate))
        duration_ms = self.fixed_duration_ms or max(
            200,
            round(len(text.split()) * self.milliseconds_per_word * 165 / speaking_rate),
        )
        rate = 48_000
        output.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(output), "wb") as target:
            target.setnchannels(1)
            target.setsampwidth(2)
            target.setframerate(rate)
            target.writeframes(b"\0\0" * round(rate * duration_ms / 1000))
        return output


def synthesize_plan(plan, *, backend, voice_config, workspace):
    if not isinstance(plan, NarrationPlan):
        raise TtsError("NarrationPlan is required.")
    if backend.name != voice_config.backend:
        raise TtsError("Voice configuration backend does not match the selected TTS backend.")
    workspace = Path(workspace).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    measured_cues = []
    audio_files = []
    used_rates = []
    for index, cue in enumerate(plan.cues):
        output = workspace / f"cue-{index:03d}.wav"
        rates = [voice_config.speaking_rate]
        if backend.supports_rate_adjustment and voice_config.maximum_speaking_rate not in rates:
            rates.append(voice_config.maximum_speaking_rate)
        for rate in rates:
            backend.synthesize(
                cue.text,
                output_path=output,
                voice=voice_config.voice,
                speaking_rate=rate,
            )
            duration_ms = wav_duration_ms(output)
            if duration_ms <= cue.max_audio_duration_ms:
                measured_cues.append(cue.with_audio_duration(duration_ms))
                audio_files.append(output)
                used_rates.append(rate)
                break
        else:
            raise NarrationDoesNotFit(
                f"Cue {cue.key!r} is {duration_ms} ms but its scene allows "
                f"{cue.max_audio_duration_ms} ms at up to "
                f"{voice_config.maximum_speaking_rate} WPM."
            )
    return (
        NarrationPlan(plan.language, plan.timeline_duration_ms, tuple(measured_cues)),
        tuple(audio_files),
        tuple(used_rates),
    )
