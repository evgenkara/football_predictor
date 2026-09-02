# Magicscore Voiceover and Captions

## Boundary and purpose

FC-006 is a downstream audiovisual finishing layer. It consumes one persisted
`content.v1` item, its immutable FC-005C scene timeline, and one explicit successful
FC-005C silent `ContentRender`:

```text
content.v1 + successful fc005c.v1 ContentRender
    ↓ stored-text narration planning
scene/phrase NarrationCue values
    ↓ local TtsBackend
measured cue WAV files
    ↓ exact delays + silence + normalization
48 kHz mono PCM timeline
    ↓ phrase-level ASS captions
FFmpeg caption burn + H.264/AAC mux
    ↓
new fc006.v1 audiovisual ContentRender + deterministic manifest
```

This layer never selects a match or signal, executes a prediction, changes a
probability, contacts a provider, resolves a crest, rewrites `content.v1`, or calls
an LLM. The accepted motion renderer remains independently reusable and produces
the historical silent source artifact unchanged.

## TTS interface and initial voice

`content_engine.audio.tts.TtsBackend` is the swappable boundary. Its synthesis
operation receives text, a controlled local WAV path, an explicit voice, and an
explicit speaking rate. FC-006 does not expose provider URLs or arbitrary command
fragments to this boundary.

The initial real backend is local eSpeak NG with voice `en-us`, default 165 WPM,
and one bounded retry at 185 WPM. English (`ContentItem.language == "en"`) is the
only supported language. The eSpeak voice validates orchestration, duration
measurement, captions, muxing, lifecycle, and provenance; it is not considered the
final production Magicscore voice. A future local or approved production backend
can implement the same interface without changes to football, predictions, content
generation, or motion rendering. Safe tests use a deterministic fake WAV backend
and do not require eSpeak.

No network TTS, model download, package installation, music, ambience, or sound
effect belongs to FC-006.

## Narration plan and scene mapping

`NarrationPlan` and `NarrationCue` are immutable. Every cue records its stable key,
scene key, speech/caption text, start and end, maximum audio duration, optional
voice role, and measured duration. The opening brand scene remains silent.

Prediction of the Day maps match identity and explicit-time context to the match
scene, a compact primary phrase made only from the stored primary label/probability
to the primary scene, one compact phrase made only from each stored supporting label/probability to its supporting
scene, and the exact stored CTA to CTA. A prediction-free Match Preview maps its
stored context to the context scene. Missing optional supporting signals create no
empty cues.

The match cue uses the canonical kickoff and the same explicit presentation
timezone as the renderer. Supporting connectors add no fact or interpretation.
Decorative graphics are never narrated.

## Speech formatting and fit

Formatting is deterministic: percentages become `N percent`; canonical dates use
English month plus ordinal day; 24-hour display times become 12-hour `AM`/`PM`
speech with an explicit timezone label. Raw ISO timestamps are rejected from TTS
text. Stored wording that contains prohibited certainty or betting language is
rejected rather than softened or reinterpreted.

Each phrase is synthesized separately and its WAV frame count is measured. Planned
character counts are never treated as duration. A cue must fit its own scene window.
If 165 WPM does not fit, a backend that supports rate adjustment may retry exactly
once at 185 WPM. Remaining overrun raises `NarrationDoesNotFit`; audio is never
truncated and rates above 185 WPM are not permitted.

The standard plan retains silence in the brand opening, at scene boundaries, and
between phrases. Cue WAVs live only in a temporary workspace removed on success or
failure.

## Audio timeline and normalization

FFmpeg resamples cue inputs to mono 48 kHz PCM, delays each by its exact cue start,
mixes non-overlapping phrases, pads silence, and trims the assembled WAV to the
source timeline duration. FC-006 uses a deterministic single-pass `loudnorm`
configuration targeting approximately -16 LUFS integrated and 7 LU loudness range.
It reserves a -3 dB normalization peak target and applies a non-boosting -3 dB
sample ceiling so AAC encoding retains practical inter-sample headroom beneath the
-1.5 dB true-peak limit. This restrained short-form normalization is a technical
baseline, not a replacement for future voice mastering.

The final track is encoded once as mono AAC at 48 kHz. Fake stereo is not created.
Audio never extends or shortens the visual timeline.

## Captions and synchronization

Captions derive directly from measured narration cues: one phrase-level ASS event
per spoken cue, with the same start and measured end. There is no independent
caption timer or word-level forced alignment.

ASS uses a 1080x1920 script canvas, centered 52 px bold white text, a strong dark
opaque/translucent box and outline, no more than two lines, 96 px side margins, and
a 260 px bottom margin. This places captions in a lower-middle/lower-third safe
zone on the renderer's established 260 px bottom-safe boundary, above its footer
and below the decorative ball trajectory and primary match/signal content. Wrapping
is deterministic at both 38 characters and a measured 888 px maximum per line.
Text that cannot fit two readable lines fails instead of shrinking.

Local FFmpeg `ass`/libass burns captions into the final video. The generated ASS
sidecar remains as a Git-ignored operational debugging artifact.

## Source validation and provenance

The caller supplies the exact source `ContentRender`; FC-006 never chooses an
arbitrary latest file. Validation requires SUCCEEDED status, the same ContentItem,
`magicscore_vertical/fc005c.v1`, a safe existing local file, matching SHA-256,
1080x1920 H.264/yuv420p at 30 fps, positive matching duration, and no audio stream.

No schema change is needed. A sorted, stable JSON manifest records content identity,
source render ID/key/hash/renderer identity, final render key, backend/version,
voice/rates/language, complete measured cue timeline, timeline duration, audio hash,
caption hash, and final video hash. It contains no absolute paths, credentials,
provider raw data, or provider identity.

Operational artifacts use:

```text
artifacts/content/audio/YYYY/MM/
artifacts/content/captions/YYYY/MM/
artifacts/content/manifests/YYYY/MM/
artifacts/content/renders/YYYY/MM/
artifacts/content/demo/
```

All are Git-ignored.

## Lifecycle, failure, and retry

Every FC-006 attempt is a new `ContentRender` with
`magicscore_vertical/fc006.v1`. QUEUED advances to RENDERING and then SUCCEEDED or
FAILED. Success persists only validated final-media metadata and streaming SHA-256.
The `ContentItem` remains RENDERED throughout. No `PublicationJob` is created.

Failure keeps the attempted row auditable, clears fake artifact metadata, removes
partial FC-006 files, and leaves the successful FC-005C row/file untouched. A retry
uses a new render key. An equivalent already-successful render-key request returns
the existing success under the current idempotency convention.
