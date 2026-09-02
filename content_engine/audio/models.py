"""Small immutable values shared by FC-006 audio stages."""

from dataclasses import dataclass, replace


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

