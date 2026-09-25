"""Small immutable values shared by FC-006/FC-006B audio stages."""

from dataclasses import dataclass, replace
import hashlib
import json
import re


CHATTERBOX_MODEL_REPOSITORY = "ResembleAI/chatterbox"
CHATTERBOX_MODEL_REVISION = "5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18"
CHATTERBOX_RUNTIME_VERSION = "0.1.7"
_MODEL_REVISION = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True, slots=True)
class VoiceConfig:
    backend: str
    voice: str
    speaking_rate: int = 165
    maximum_speaking_rate: int = 185
    language: str = "en"

    def __post_init__(self):
        if not self.backend.strip() or not self.voice.strip():
            raise ValueError("Voice backend and voice must be explicit.")
        if not 155 <= self.speaking_rate <= self.maximum_speaking_rate <= 185:
            raise ValueError("Speaking rate must stay within the FC-006 155..185 WPM bounds.")


@dataclass(frozen=True, slots=True)
class NeuralVoiceConfig:
    """Auditable, bounded Chatterbox controls; never accepts reference audio."""

    backend: str = "chatterbox"
    model_repository: str = CHATTERBOX_MODEL_REPOSITORY
    model_revision: str = CHATTERBOX_MODEL_REVISION
    model_variant: str = "english-default"
    runtime_package_version: str = CHATTERBOX_RUNTIME_VERSION
    device: str = "cpu"
    language: str = "en"
    voice_profile: str = "neutral-analyst"
    exaggeration: float = 0.50
    cfg_weight: float = 0.45
    temperature: float = 0.80
    repetition_penalty: float = 1.20
    min_p: float = 0.05
    top_p: float = 1.00
    seed: int = 20260902
    playback_tempo: float = 0.88
    timing_policy: str = "natural-generation-then-approved-playback-tempo"

    def __post_init__(self):
        if self.backend != "chatterbox":
            raise ValueError("Neural voice backend must be chatterbox.")
        if self.model_repository != CHATTERBOX_MODEL_REPOSITORY:
            raise ValueError("Only the official ResembleAI Chatterbox model is supported.")
        if not _MODEL_REVISION.fullmatch(self.model_revision):
            raise ValueError("Chatterbox model revision must be a 40-character commit hash.")
        if self.model_variant != "english-default" or self.language != "en":
            raise ValueError("FC-006B supports the default English Chatterbox model only.")
        if (
            not isinstance(self.runtime_package_version, str)
            or not re.fullmatch(r"\d+\.\d+\.\d+", self.runtime_package_version)
        ):
            raise ValueError("Chatterbox runtime package version must be pinned.")
        if self.device not in {"cpu", "cuda"}:
            raise ValueError("Chatterbox device must be cpu or cuda.")
        if self.voice_profile not in {
            "neutral-analyst", "energetic-analyst", "restrained-analyst"
        }:
            raise ValueError("Unsupported Magicscore neural voice profile.")
        if not 0.30 <= self.exaggeration <= 0.65:
            raise ValueError("Chatterbox exaggeration must stay within 0.30..0.65.")
        if not 0.30 <= self.cfg_weight <= 0.60:
            raise ValueError("Chatterbox cfg_weight must stay within 0.30..0.60.")
        if not 0.50 <= self.temperature <= 1.00:
            raise ValueError("Chatterbox temperature must stay within 0.50..1.00.")
        if not 1.00 <= self.repetition_penalty <= 1.50:
            raise ValueError("Chatterbox repetition_penalty must stay within 1.00..1.50.")
        if not 0.01 <= self.min_p <= 0.20 or not 0.80 <= self.top_p <= 1.00:
            raise ValueError("Chatterbox probability controls are outside safe bounds.")
        if (
            isinstance(self.seed, bool)
            or not isinstance(self.seed, int)
            or not 0 <= self.seed <= 2**32 - 1
        ):
            raise ValueError("Chatterbox seed must be an unsigned 32-bit integer.")
        if not 0.85 <= self.playback_tempo <= 1.00:
            raise ValueError("Neural playback tempo must stay within 0.85..1.00.")
        if self.timing_policy != "natural-generation-then-approved-playback-tempo":
            raise ValueError("Unsupported neural timing policy.")

    @property
    def voice(self):
        return self.voice_profile

    @property
    def speaking_rate(self):
        return None

    @property
    def maximum_speaking_rate(self):
        return None

    @property
    def generation_parameters(self):
        return {
            "cfg_weight": self.cfg_weight,
            "exaggeration": self.exaggeration,
            "min_p": self.min_p,
            "repetition_penalty": self.repetition_penalty,
            "temperature": self.temperature,
            "top_p": self.top_p,
        }

    @property
    def identity(self):
        payload = {
            "backend": self.backend,
            "device": self.device,
            "generation_parameters": self.generation_parameters,
            "language": self.language,
            "model_repository": self.model_repository,
            "model_revision": self.model_revision,
            "model_variant": self.model_variant,
            "playback_tempo": self.playback_tempo,
            "runtime_package_version": self.runtime_package_version,
            "seed": self.seed,
            "timing_policy": self.timing_policy,
            "voice_profile": self.voice_profile,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class NarrationCue:
    key: str
    scene_key: str
    text: str
    start_ms: int
    end_ms: int
    max_audio_duration_ms: int
    caption_text: str
    voice_role: str = "narrator"
    audio_duration_ms: int | None = None

    def with_audio_duration(self, duration_ms):
        if duration_ms <= 0 or duration_ms > self.max_audio_duration_ms:
            raise ValueError("Measured cue duration does not fit its scene allocation.")
        return replace(
            self,
            end_ms=self.start_ms + duration_ms,
            audio_duration_ms=duration_ms,
        )


@dataclass(frozen=True, slots=True)
class NarrationPlan:
    language: str
    timeline_duration_ms: int
    cues: tuple[NarrationCue, ...]
