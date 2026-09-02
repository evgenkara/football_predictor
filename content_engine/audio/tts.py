"""Swappable local-only TTS boundary and isolated FC-006B neural adapter."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Protocol, runtime_checkable
import wave

from content_engine.audio.models import NarrationPlan, NeuralVoiceConfig, VoiceConfig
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
    return validate_wav(path)["duration_ms"]


def validate_wav(path, *, expected_channels=None):
    try:
        with wave.open(str(path), "rb") as source:
            if (
                source.getcomptype() != "NONE"
                or source.getframerate() <= 0
                or source.getnframes() <= 0
                or source.getnchannels() <= 0
                or source.getsampwidth() not in {1, 2, 3, 4}
            ):
                raise TtsError("TTS WAV must contain positive-duration audio.")
            if expected_channels is not None and source.getnchannels() != expected_channels:
                raise TtsError("TTS WAV has an unexpected channel count.")
            return {
                "channels": source.getnchannels(),
                "duration_ms": round(source.getnframes() * 1000 / source.getframerate()),
                "frames": source.getnframes(),
                "sample_rate": source.getframerate(),
                "sample_width": source.getsampwidth(),
            }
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

    @property
    def manifest_metadata(self):
        return {
            "generation_parameters": {},
            "playback_tempo": 1.0,
            "seed": None,
            "tts_device": "cpu",
            "tts_model_repository": None,
            "tts_model_revision": None,
            "tts_model_variant": self.name,
            "tts_runtime_version": self.version,
            "voice_profile": None,
        }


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

    @property
    def manifest_metadata(self):
        return {
            "generation_parameters": {},
            "playback_tempo": 1.0,
            "seed": None,
            "tts_device": "test",
            "tts_model_repository": None,
            "tts_model_revision": None,
            "tts_model_variant": self.name,
            "tts_runtime_version": self.version,
            "voice_profile": None,
        }


class ChatterboxTtsBackend:
    """Safe subprocess adapter to an ignored, repository-local neural runtime."""

    name = "chatterbox"
    supports_rate_adjustment = False

    def __init__(
        self,
        config,
        *,
        runtime_root=None,
        worker_script=None,
        timeout=1800,
    ):
        if not isinstance(config, NeuralVoiceConfig):
            raise TtsError("NeuralVoiceConfig is required for Chatterbox.")
        repo_root = Path(__file__).resolve().parents[2]
        self.config = config
        self.runtime_root = Path(
            runtime_root or repo_root / ".runtime/tts/chatterbox"
        ).resolve()
        self.worker_script = Path(
            worker_script or repo_root / "scripts/tts/chatterbox_worker.py"
        ).resolve()
        # Preserve the venv entry point instead of resolving its symlink to system Python.
        self.python = self.runtime_root / "venv/bin/python"
        self.model_root = (self.runtime_root / "models").resolve()
        self.model_path = (self.model_root / config.model_revision).resolve()
        self.timeout = timeout
        self.version = config.runtime_package_version
        self.last_worker_metadata = None
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
            raise TtsError("Chatterbox worker timeout must be a positive integer.")
        if not self.model_path.is_relative_to(self.model_root):
            raise TtsError("Chatterbox model path escapes the configured runtime.")
        if not self.python.is_file():
            raise TtsError("Isolated Chatterbox runtime is unavailable.")
        if not self.worker_script.is_file() or self.worker_script.suffix != ".py":
            raise TtsError("Local Chatterbox worker is unavailable.")
        required = (
            "conds.pt", "s3gen.safetensors", "t3_cfg.safetensors",
            "tokenizer.json", "ve.safetensors",
        )
        if not self.model_path.is_dir() or any(
            not (self.model_path / filename).is_file() for filename in required
        ):
            raise TtsError(
                "Pinned Chatterbox model is missing from the local runtime cache."
            )

    def _task(self, text, output, config):
        if not isinstance(text, str) or not text.strip():
            raise TtsError("Chatterbox text must be non-empty.")
        if not isinstance(config, NeuralVoiceConfig):
            raise TtsError("Chatterbox task configuration is invalid.")
        if (
            config.model_repository != self.config.model_repository
            or config.model_revision != self.config.model_revision
            or config.model_variant != self.config.model_variant
            or config.runtime_package_version != self.config.runtime_package_version
            or config.device != self.config.device
        ):
            raise TtsError("A Chatterbox batch must share one pinned model and device.")
        return {
            "generation_parameters": config.generation_parameters,
            "output": output.name,
            "seed": config.seed,
            "text": text.strip(),
            "voice_profile": config.voice_profile,
        }

    def _run_tasks(self, tasks):
        if not tasks:
            raise TtsError("Chatterbox batch cannot be empty.")
        resolved = []
        workspace = None
        payload_tasks = []
        for text, output_path, config in tasks:
            if "://" in str(output_path).lower():
                raise TtsError("TTS output must be a local WAV path.")
            output = Path(output_path).resolve()
            if output.suffix.lower() != ".wav":
                raise TtsError("TTS output must be a local WAV path.")
            output.parent.mkdir(parents=True, exist_ok=True)
            if workspace is None:
                workspace = output.parent
            if output.parent != workspace or output.name in {path.name for path in resolved}:
                raise TtsError("Chatterbox batch outputs must be unique sibling WAV files.")
            if output.exists():
                output.unlink()
            resolved.append(output)
            payload_tasks.append(self._task(text, output, config))

        request_payload = {
            "device": self.config.device,
            "language": self.config.language,
            "model_repository": self.config.model_repository,
            "model_revision": self.config.model_revision,
            "model_variant": self.config.model_variant,
            "offline": True,
            "runtime_package_version": self.config.runtime_package_version,
            "schema_version": 1,
            "tasks": payload_tasks,
        }
        request_handle = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", suffix=".json", prefix="chatterbox-request-",
            dir=workspace, delete=False,
        )
        request = Path(request_handle.name)
        response = request.with_name(request.stem.replace("request", "response") + ".json")
        try:
            json.dump(request_payload, request_handle, sort_keys=True)
            request_handle.write("\n")
            request_handle.close()
            environment = os.environ.copy()
            environment.update(
                {
                    "HF_HOME": str(self.runtime_root / "cache/huggingface"),
                    "HF_HUB_OFFLINE": "1",
                    "TRANSFORMERS_OFFLINE": "1",
                }
            )
            try:
                result = subprocess.run(
                    [
                        str(self.python), str(self.worker_script),
                        "--request", str(request),
                        "--response", str(response),
                        "--runtime-root", str(self.runtime_root),
                    ],
                    cwd=self.runtime_root,
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    check=False,
                    shell=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise TtsError("Local Chatterbox worker failed or timed out.") from exc
            response_payload = None
            if response.is_file():
                try:
                    response_payload = json.loads(response.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    response_payload = None
            if result.returncode or not isinstance(response_payload, dict):
                detail = ""
                if isinstance(response_payload, dict):
                    detail = str(response_payload.get("error", ""))[:240]
                suffix = f" ({detail})" if detail else ""
                raise TtsError(f"Local Chatterbox worker failed{suffix}.")
            if response_payload.get("success") is not True:
                raise TtsError("Local Chatterbox worker did not report success.")
            outputs = response_payload.get("outputs")
            if not isinstance(outputs, list) or len(outputs) != len(resolved):
                raise TtsError("Local Chatterbox worker returned invalid metadata.")
            for output in resolved:
                if not output.is_file() or output.stat().st_size == 0:
                    raise TtsError("Local Chatterbox worker did not produce audio.")
                wav_metadata = validate_wav(output, expected_channels=1)
                if wav_metadata["duration_ms"] > 120_000:
                    raise TtsError("Local Chatterbox worker produced implausibly long audio.")
            self.last_worker_metadata = {
                key: response_payload.get(key)
                for key in (
                    "cuda_available", "cuda_device_name", "cuda_peak_allocated_bytes",
                    "cuda_peak_reserved_bytes", "device", "model_allocated_bytes",
                    "model_device", "model_repository", "model_reserved_bytes",
                    "model_revision", "model_variant", "runtime_version", "torch_version",
                )
            }
            if self.last_worker_metadata["device"] != self.config.device:
                raise TtsError("Chatterbox worker used a different device than requested.")
            if self.config.device == "cuda" and (
                self.last_worker_metadata["cuda_available"] is not True
                or self.last_worker_metadata["model_device"] != "cuda"
            ):
                raise TtsError("Chatterbox worker did not load the model onto requested CUDA.")
            if self.last_worker_metadata["model_revision"] != self.config.model_revision:
                raise TtsError("Chatterbox worker model revision does not match configuration.")
            if self.last_worker_metadata["runtime_version"] != self.version:
                raise TtsError("Chatterbox worker runtime version does not match configuration.")
            return tuple(resolved)
        finally:
            if not request_handle.closed:
                request_handle.close()
            for operational in (request, response):
                if operational.is_file():
                    operational.unlink()

    def synthesize(self, text, *, output_path, voice, speaking_rate):
        if voice != self.config.voice_profile or speaking_rate is not None:
            raise TtsError("Chatterbox uses its typed voice profile, not WPM controls.")
        return self._run_tasks(((text, output_path, self.config),))[0]

    def synthesize_batch(self, items, *, voice, speaking_rate):
        if voice != self.config.voice_profile or speaking_rate is not None:
            raise TtsError("Chatterbox uses its typed voice profile, not WPM controls.")
        return self._run_tasks(
            tuple((text, output_path, self.config) for text, output_path in items)
        )

    def synthesize_profiles(self, text, candidates, output_paths):
        if len(candidates) != len(output_paths):
            raise TtsError("Audition profiles and outputs must align.")
        return self._run_tasks(
            tuple((text, output, config) for config, output in zip(candidates, output_paths))
        )

    @property
    def manifest_metadata(self):
        torch_version = None
        if self.last_worker_metadata:
            torch_version = self.last_worker_metadata.get("torch_version")
        runtime = f"chatterbox-tts=={self.version}"
        if torch_version:
            runtime += f"; torch=={torch_version}"
        return {
            "generation_parameters": self.config.generation_parameters,
            "playback_tempo": self.config.playback_tempo,
            "seed": self.config.seed,
            "tts_cuda_device_name": (
                self.last_worker_metadata.get("cuda_device_name")
                if self.last_worker_metadata else None
            ),
            "tts_cuda_peak_allocated_bytes": (
                self.last_worker_metadata.get("cuda_peak_allocated_bytes")
                if self.last_worker_metadata else None
            ),
            "tts_cuda_peak_reserved_bytes": (
                self.last_worker_metadata.get("cuda_peak_reserved_bytes")
                if self.last_worker_metadata else None
            ),
            "tts_device": self.config.device,
            "tts_model_device": (
                self.last_worker_metadata.get("model_device")
                if self.last_worker_metadata else None
            ),
            "tts_model_repository": self.config.model_repository,
            "tts_model_revision": self.config.model_revision,
            "tts_model_variant": self.config.model_variant,
            "tts_runtime_version": runtime,
            "voice_profile": self.config.voice_profile,
        }


def _tempo_adjust(path, factor, *, ffmpeg_binary="ffmpeg", timeout=60):
    if not 0.85 <= factor <= 1.08 or factor == 1.0:
        raise TtsError("Neural tempo adjustment is outside the approved safe range.")
    source = Path(path).resolve()
    temporary_handle = tempfile.NamedTemporaryFile(
        suffix=".wav", prefix="tempo-", dir=source.parent, delete=False
    )
    temporary = Path(temporary_handle.name)
    temporary_handle.close()
    try:
        result = subprocess.run(
            [
                ffmpeg_binary, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-protocol_whitelist", "file", "-i", str(source),
                "-filter:a", f"atempo={factor:.6f}", "-ac", "1",
                "-c:a", "pcm_s16le", str(temporary),
            ],
            capture_output=True, text=True, timeout=timeout, check=False, shell=False,
        )
        if result.returncode:
            raise TtsError("FFmpeg could not apply the approved neural playback tempo.")
        validate_wav(temporary, expected_channels=1)
        os.replace(temporary, source)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TtsError("FFmpeg neural tempo adjustment failed or timed out.") from exc
    finally:
        if temporary.exists():
            temporary.unlink()
    return source


def synthesize_plan(
    plan, *, backend, voice_config, workspace, ffmpeg_binary="ffmpeg", timeout=60
):
    if not isinstance(plan, NarrationPlan):
        raise TtsError("NarrationPlan is required.")
    if backend.name != voice_config.backend:
        raise TtsError("Voice configuration backend does not match the selected TTS backend.")
    workspace = Path(workspace).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    if not isinstance(voice_config, (VoiceConfig, NeuralVoiceConfig)):
        raise TtsError("A supported immutable voice configuration is required.")
    outputs = tuple(workspace / f"cue-{index:03d}.wav" for index in range(len(plan.cues)))
    measured_cues, audio_files, used_rates, tempo_adjustments = [], [], [], []
    if isinstance(voice_config, NeuralVoiceConfig):
        if not hasattr(backend, "synthesize_batch"):
            raise TtsError("Neural backend must support one-model-load batch synthesis.")
        backend.synthesize_batch(
            tuple((cue.text, output) for cue, output in zip(plan.cues, outputs)),
            voice=voice_config.voice,
            speaking_rate=None,
        )
        for cue, output in zip(plan.cues, outputs):
            tempo_factor = voice_config.playback_tempo
            if tempo_factor != 1.0:
                _tempo_adjust(
                    output, tempo_factor, ffmpeg_binary=ffmpeg_binary, timeout=timeout
                )
            duration_ms = wav_duration_ms(output)
            if duration_ms > cue.max_audio_duration_ms:
                raise NarrationDoesNotFit(
                    f"Cue {cue.key!r} is {duration_ms} ms but its scene allows "
                    f"{cue.max_audio_duration_ms} ms at the approved neural playback tempo."
                )
            measured_cues.append(cue.with_audio_duration(duration_ms))
            audio_files.append(output)
            used_rates.append(None)
            tempo_adjustments.append(round(tempo_factor, 6))
    else:
        for cue, output in zip(plan.cues, outputs):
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
                    tempo_adjustments.append(1.0)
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
        tuple(tempo_adjustments),
    )
