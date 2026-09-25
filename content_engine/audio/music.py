"""Original deterministic procedural music beds and conservative voice mixing."""

from array import array
from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
import sys
import wave

from content_engine.audio.models import NarrationCue
from content_engine.presentation import MusicTheme


SAMPLE_RATE = 48_000
SAMPLE_WIDTH = 2
CHANNELS = 1
MUSIC_SOURCE_TYPE = "procedural"
MIX_POLICY = "cue-window-smooth-duck.v1"
PROTOTYPE_GENERATOR_VERSION = "magicscore-procedural-prototype.v1"
DUCK_ATTACK_MS = 160
DUCK_RELEASE_MS = 520
VOICE_GAIN = 0.92


@dataclass(frozen=True, slots=True)
class ProceduralMusicConfig:
    theme_key: str
    bpm: int
    seed: int
    generator_version: str
    procedural_pattern: str
    tonal_center_hz: float
    fade_in_ms: int
    fade_out_ms: int


@dataclass(frozen=True, slots=True)
class MusicBed:
    path: Path
    theme_key: str
    generator: str
    generator_version: str
    seed: int | None
    bpm: int | None
    source_type: str
    sha256: str
    duration_ms: int
    sample_rate: int
    peak: float
    rms: float
    source_asset: object | None = None


@dataclass(frozen=True, slots=True)
class MixResult:
    path: Path
    policy: str
    voice_gain: float
    music_gain: float
    duck_gain: float
    attack_ms: int
    release_ms: int
    peak: float
    rms: float
    clipped_samples: int


def _safe_wav_path(path, *, must_exist=False):
    raw = str(path).lower()
    if "://" in raw:
        raise ValueError("Music paths must be local WAV files.")
    resolved = Path(path).resolve()
    if resolved.suffix.lower() != ".wav":
        raise ValueError("Music paths must use .wav.")
    if must_exist and not resolved.is_file():
        raise ValueError("WAV input does not exist.")
    return resolved


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _smoothstep(value):
    value = max(0.0, min(1.0, value))
    return value * value * (3.0 - 2.0 * value)


def _envelope(phase, decay):
    return math.exp(-max(0.0, phase) * decay)


def _noise(seed, sample_index):
    # Stateless integer hash: deterministic across processes and Python versions.
    value = (sample_index + seed * 0x9E3779B1) & 0xFFFFFFFF
    value ^= value >> 16
    value = (value * 0x7FEB352D) & 0xFFFFFFFF
    value ^= value >> 15
    value = (value * 0x846CA68B) & 0xFFFFFFFF
    value ^= value >> 16
    return (value / 0xFFFFFFFF) * 2.0 - 1.0


def _brand_ident(t):
    if not 0 <= t < 0.62:
        return 0.0
    first = math.sin(2 * math.pi * 659.255 * t) * _envelope(t, 7.0)
    delayed = max(0.0, t - 0.22)
    second = math.sin(2 * math.pi * 783.991 * delayed) * _envelope(delayed, 8.5) if t >= 0.22 else 0.0
    return 0.075 * (first + second)


def _prediction_sample(t, beat, beat_phase, theme, index):
    sequence = (1.0, 1.189207, 1.33484, 1.189207)
    note = sequence[int(beat) % len(sequence)]
    kick = math.sin(2 * math.pi * (52 + 36 * _envelope(beat_phase, 8)) * t) * _envelope(beat_phase, 11)
    bass = math.sin(2 * math.pi * theme.tonal_center_hz * note * t) * (0.72 if beat_phase < 0.58 else 0.18)
    half_phase = (beat * 2) % 1
    digital = math.sin(2 * math.pi * 920 * t) * _envelope(half_phase, 28)
    pad = (math.sin(2 * math.pi * 220 * t) + 0.55 * math.sin(2 * math.pi * 277.18 * t)) * 0.5
    texture = _noise(theme.seed, index) * (0.018 if int(beat * 4) % 4 == 3 else 0.006)
    return 0.34 * kick + 0.21 * bass + 0.075 * digital + 0.11 * pad + texture


def _preview_sample(t, beat, beat_phase, theme, index):
    two_beat_phase = (beat % 2) / 2
    impact = math.sin(2 * math.pi * (46 + 20 * _envelope(two_beat_phase, 5)) * t) * _envelope(two_beat_phase, 8)
    chord = (1.0, 1.498307, 2.0)
    pad = sum(math.sin(2 * math.pi * theme.tonal_center_hz * ratio * 2 * t + ratio) for ratio in chord) / 3
    rise = (beat % 8) / 8
    atmosphere = _noise(theme.seed, index) * (0.018 + 0.025 * rise)
    accent_phase = (beat + 0.5) % 4
    accent = math.sin(2 * math.pi * 164.81 * t) * _envelope(accent_phase, 9) if accent_phase < 1 else 0
    return 0.30 * impact + 0.25 * pad + 0.10 * accent + atmosphere


def _stat_sample(t, beat, beat_phase, theme, index):
    quarter_phase = (beat * 4) % 1
    tick_frequency = 1280 if int(beat * 4) % 2 else 880
    tick = math.sin(2 * math.pi * tick_frequency * t) * _envelope(quarter_phase, 42)
    offbeat = (beat + 0.5) % 1
    bass = math.sin(2 * math.pi * theme.tonal_center_hz * t) * _envelope(offbeat, 10)
    tonal = math.sin(2 * math.pi * theme.tonal_center_hz * 3 * t + 0.35 * math.sin(2 * math.pi * 0.2 * t))
    click_noise = _noise(theme.seed, index) * _envelope(quarter_phase, 55)
    return 0.16 * tick + 0.16 * bass + 0.095 * tonal + 0.035 * click_noise


def _recap_sample(t, beat, beat_phase, theme, index):
    bar_beat = int(beat) % 4
    kick = math.sin(2 * math.pi * (43 + 30 * _envelope(beat_phase, 8)) * t) * _envelope(beat_phase, 10) if bar_beat in (0, 2) else 0
    snare = _noise(theme.seed, index) * _envelope(beat_phase, 22) if bar_beat in (1, 3) else 0
    bass_note = (1.0, 1.0, 1.189207, 0.890899)[bar_beat]
    bass = math.sin(2 * math.pi * theme.tonal_center_hz * bass_note * t) * (0.68 if beat_phase < 0.55 else 0.2)
    cadence_phase = (beat * 2) % 1
    cadence = math.sin(2 * math.pi * 196 * t) * _envelope(cadence_phase, 18)
    dark_pad = math.sin(2 * math.pi * theme.tonal_center_hz * 2 * t) + 0.4 * math.sin(2 * math.pi * theme.tonal_center_hz * 3 * t)
    return 0.37 * kick + 0.08 * snare + 0.22 * bass + 0.07 * cadence + 0.09 * dark_pad


def _weekend_sample(t, beat, beat_phase, theme, index):
    bar_beat = int(beat) % 4
    kick = math.sin(2 * math.pi * (58 + 28 * _envelope(beat_phase, 9)) * t) * _envelope(beat_phase, 12)
    clap_phase = (beat + 0.5) % 2
    clap = _noise(theme.seed, index) * _envelope(clap_phase, 30) if clap_phase < 1 else 0
    note = (1.0, 1.259921, 1.498307, 1.259921)[bar_beat]
    bass = math.sin(2 * math.pi * theme.tonal_center_hz * note * t) * (0.62 if beat_phase < 0.54 else 0.16)
    guide_tick = math.sin(2 * math.pi * 1046.5 * t) * _envelope((beat * 2) % 1, 34)
    return 0.30 * kick + 0.065 * clap + 0.22 * bass + 0.07 * guide_tick


def _round_recap_sample(t, beat, beat_phase, theme, index):
    bar_beat = int(beat) % 4
    kick = math.sin(2 * math.pi * (54 + 32 * _envelope(beat_phase, 9)) * t) * _envelope(beat_phase, 12)
    snare_phase = (beat + 0.5) % 2
    snare = _noise(theme.seed, index) * _envelope(snare_phase, 26) if snare_phase < 1 else 0
    note = (1.0, 1.259921, 1.498307, 1.122462)[bar_beat]
    bass = math.sin(2 * math.pi * theme.tonal_center_hz * note * t) * (0.66 if beat_phase < 0.52 else 0.15)
    ticker = math.sin(2 * math.pi * 1318.5 * t) * _envelope((beat * 4) % 1, 44)
    brass = math.sin(2 * math.pi * theme.tonal_center_hz * 4 * t) * (0.20 + 0.12 * math.sin(2 * math.pi * 0.25 * t))
    return 0.32 * kick + 0.07 * snare + 0.23 * bass + 0.05 * ticker + 0.10 * brass


_SYNTHESIZERS = {
    "prediction_pulse": _prediction_sample,
    "preview_rise": _preview_sample,
    "stat_ticks": _stat_sample,
    "recap_weight": _recap_sample,
    "weekend_tick": _weekend_sample,
    "round_recap": _round_recap_sample,
}

_PROTOTYPE_CONFIGS = {
    "electronic_technology": ProceduralMusicConfig("electronic_technology", 110, 70011, PROTOTYPE_GENERATOR_VERSION, "prediction_pulse", 55.0, 450, 900),
    "cinematic_anticipation": ProceduralMusicConfig("cinematic_anticipation", 100, 70021, PROTOTYPE_GENERATOR_VERSION, "preview_rise", 49.0, 650, 1200),
    "clean_data_groove": ProceduralMusicConfig("clean_data_groove", 96, 70031, PROTOTYPE_GENERATOR_VERSION, "stat_ticks", 65.41, 320, 750),
    "dark_sports_recap": ProceduralMusicConfig("dark_sports_recap", 90, 70041, PROTOTYPE_GENERATOR_VERSION, "recap_weight", 43.65, 420, 1100),
    "weekend_anticipation": ProceduralMusicConfig("weekend_anticipation", 105, 70051, PROTOTYPE_GENERATOR_VERSION, "weekend_tick", 58.27, 380, 900),
    "sports_broadcast_recap": ProceduralMusicConfig("sports_broadcast_recap", 104, 70061, PROTOTYPE_GENERATOR_VERSION, "round_recap", 55.0, 360, 900),
}


def get_prototype_music_config(theme):
    if not isinstance(theme, MusicTheme):
        raise TypeError("theme must be a MusicTheme.")
    return _PROTOTYPE_CONFIGS[theme.key]


def _write_pcm(path, samples):
    pcm = array("h", samples)
    if sys.byteorder != "little":
        pcm.byteswap()
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(CHANNELS)
        output.setsampwidth(SAMPLE_WIDTH)
        output.setframerate(SAMPLE_RATE)
        output.writeframes(pcm.tobytes())


def analyze_wav(path):
    source = _safe_wav_path(path, must_exist=True)
    with wave.open(str(source), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE):
            raise ValueError("WAV must be mono 16-bit PCM at 48 kHz.")
        count = wav.getnframes()
        pcm = array("h")
        pcm.frombytes(wav.readframes(count))
    if sys.byteorder != "little":
        pcm.byteswap()
    peak = max((abs(sample) for sample in pcm), default=0) / 32768
    rms = math.sqrt(sum((sample / 32768) ** 2 for sample in pcm) / max(1, len(pcm)))
    return count, peak, rms


def generate_music_bed(config, duration_ms, output_path, *, seed=None):
    """Generate a prototype/test bed; production callers must use stock.py."""

    if not isinstance(config, ProceduralMusicConfig):
        raise TypeError("config must be a ProceduralMusicConfig.")
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or duration_ms <= 0:
        raise ValueError("Music duration must be a positive integer number of milliseconds.")
    path = _safe_wav_path(output_path)
    if path.exists():
        raise ValueError("Refusing to overwrite a generated music bed.")
    resolved_seed = config.seed if seed is None else seed
    if isinstance(resolved_seed, bool) or not isinstance(resolved_seed, int) or resolved_seed < 0:
        raise ValueError("Music seed must be a non-negative integer.")
    synthesizer = _SYNTHESIZERS[config.procedural_pattern]
    frame_count = round(duration_ms * SAMPLE_RATE / 1000)
    seconds_per_beat = 60.0 / config.bpm
    samples = []
    for index in range(frame_count):
        t = index / SAMPLE_RATE
        beat = t / seconds_per_beat
        beat_phase = beat % 1.0
        value = synthesizer(t, beat, beat_phase, config, index + resolved_seed) + _brand_ident(t)
        fade_in = min(1.0, index / max(1, round(config.fade_in_ms * SAMPLE_RATE / 1000)))
        remaining = frame_count - 1 - index
        fade_out = min(1.0, remaining / max(1, round(config.fade_out_ms * SAMPLE_RATE / 1000)))
        value *= _smoothstep(fade_in) * _smoothstep(fade_out)
        samples.append(round(max(-0.92, min(0.92, value)) * 32767))
    _write_pcm(path, samples)
    frames, peak, rms = analyze_wav(path)
    return MusicBed(
        path, config.theme_key, "python-pcm-synthesis", config.generator_version,
        resolved_seed, config.bpm, "procedural_prototype", _sha256(path),
        round(frames * 1000 / SAMPLE_RATE), SAMPLE_RATE, peak, rms,
    )


def music_gain_at_ms(time_ms, cues, theme, *, attack_ms=DUCK_ATTACK_MS, release_ms=DUCK_RELEASE_MS):
    gain = 1.0
    for cue in cues:
        if not isinstance(cue, NarrationCue):
            raise TypeError("Ducking cues must be NarrationCue values.")
        if cue.start_ms - attack_ms <= time_ms < cue.start_ms:
            progress = (time_ms - (cue.start_ms - attack_ms)) / max(1, attack_ms)
            candidate = 1.0 - (1.0 - theme.duck_gain) * _smoothstep(progress)
        elif cue.start_ms <= time_ms <= cue.end_ms:
            candidate = theme.duck_gain
        elif cue.end_ms < time_ms <= cue.end_ms + release_ms:
            progress = (time_ms - cue.end_ms) / max(1, release_ms)
            candidate = theme.duck_gain + (1.0 - theme.duck_gain) * _smoothstep(progress)
        else:
            candidate = 1.0
        gain = min(gain, candidate)
    return gain


def mix_voice_and_music(voice_path, music_bed, cues, output_path, *, theme):
    if not isinstance(music_bed, MusicBed) or not isinstance(theme, MusicTheme):
        raise TypeError("A MusicBed and MusicTheme are required.")
    voice = _safe_wav_path(voice_path, must_exist=True)
    output = _safe_wav_path(output_path)
    if output.exists():
        raise ValueError("Refusing to overwrite a mixed audio artifact.")
    with wave.open(str(voice), "rb") as voice_wav, wave.open(str(music_bed.path), "rb") as music_wav:
        contract = (CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE)
        if (voice_wav.getnchannels(), voice_wav.getsampwidth(), voice_wav.getframerate()) != contract:
            raise ValueError("Voice WAV does not match the 48 kHz mono PCM contract.")
        if (music_wav.getnchannels(), music_wav.getsampwidth(), music_wav.getframerate()) != contract:
            raise ValueError("Music WAV does not match the 48 kHz mono PCM contract.")
        if voice_wav.getnframes() != music_wav.getnframes():
            raise ValueError("Voice and music must have exactly matching durations.")
        voice_pcm, music_pcm = array("h"), array("h")
        voice_pcm.frombytes(voice_wav.readframes(voice_wav.getnframes()))
        music_pcm.frombytes(music_wav.readframes(music_wav.getnframes()))
    if sys.byteorder != "little":
        voice_pcm.byteswap()
        music_pcm.byteswap()
    mixed = []
    clipped = 0
    for index, (voice_sample, music_sample) in enumerate(zip(voice_pcm, music_pcm)):
        time_ms = index * 1000 / SAMPLE_RATE
        duck = music_gain_at_ms(time_ms, cues, theme)
        value = voice_sample * VOICE_GAIN + music_sample * theme.base_gain * duck
        if abs(value) > 32767:
            clipped += 1
        mixed.append(round(max(-32767, min(32767, value))))
    _write_pcm(output, mixed)
    _frames, peak, rms = analyze_wav(output)
    return MixResult(
        output, MIX_POLICY, VOICE_GAIN, theme.base_gain, theme.duck_gain,
        DUCK_ATTACK_MS, DUCK_RELEASE_MS, peak, rms, clipped,
    )
