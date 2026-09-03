# Magicscore Voiceover and Captions

## FC-007A format narration dispatch

Narration uses the same explicit content-format registry as visual scene planning.
Each format selects factual phrases and cue-to-scene mapping; the existing shared
TTS backend, measured-duration policy, exact audio assembly, ASS caption generation,
caption styling, and AAC mux remain unchanged.

Prediction of the Day retains its accepted narration plan. Match Preview narrates
matchup, context, an optional restrained model signal, and CTA. Stat Battle narrates
only displayed recent-form values. Post-match Review narrates the final score and
every pre-selected signal with `Correct` or `Incorrect`. Spoken and compact caption
forms may differ only for timing/readability; both retain the same facts.

FC-006B's neutral-analyst Chatterbox profile and playback tempo `0.88` remain the
production candidate. FC-007A performs no voice audition, tuning, model download,
CUDA work, or caption-style redesign.

FC-007A.1 adds one approved-stock `MusicTheme` selection policy per format after the
unchanged narration stage. The exact measured voice timeline drives smooth
cue-window music ducking; music rises only in gaps and fades out at the visual end.
The final contract remains one mono AAC stream at 48 kHz. Production fails closed
unless a local schema-free manifest pins an approved Pixabay/Mixkit file, its source
and license pages, acquisition date, exact SHA, media metadata, and intended format.
Rendering makes no download or external request. The procedural backend is retained
only for explicitly marked prototype/tests and is never a production fallback.
The audiovisual renderer version is `fc007b2.av.v1`. See
[Content Presentation](CONTENT_PRESENTATION.md).

## FC-006B neural production candidate

FC-006B changes only the voice backend and deterministic presentation phrasing.
The accepted FC-006 timing, ASS caption design, exact 48 kHz mono timeline,
loudness stage, FC-005C visual source, and FFmpeg mux remain the same. The final
renderer identity is `magicscore_vertical/fc006b.v1`; historical `fc006.v1`
renders remain valid.

```text
existing NarrationPlan / NarrationCue
    ↓ ChatterboxTtsBackend
safe local subprocess + JSON request (shell=False, explicit timeout)
    ↓ ignored isolated Python runtime
pinned ResembleAI/chatterbox model loaded from local disk
    ↓ measured mono PCM cue WAVs
existing FC-006 timeline / ASS / normalization / mux
```

The production candidate is the official original English Chatterbox model through
`chatterbox-tts==0.1.7`, pinned to model revision
`5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18`. The application `.venv` and
`requirements.txt` contain no neural dependencies. See `docs/LOCAL_TTS_RUNTIME.md`
for the isolated runtime and exact recreation steps.

Chatterbox code and selected model metadata state MIT licensing. That documented
license permits commercial use subject to its terms; this project record is not
legal advice. No reference audio is accepted, downloaded, or supplied. Celebrity,
commentator, or public-figure imitation and unauthorized voice cloning are outside
FC-006B.

Three immutable audition profiles vary only supported generation controls:

- A, neutral analyst: exaggeration 0.50, CFG 0.45, temperature 0.80;
- B, slightly energetic analyst: exaggeration 0.58, CFG 0.40, temperature 0.80;
- C, restrained analyst: exaggeration 0.45, CFG 0.50, temperature 0.75.

All use the model-provided default conditionals and seed `20260902`. Profile A is
marked `production_candidate`, pending human listening; none is declared the final
Magicscore voice. Paralinguistic tags are rejected. Standalone audition WAVs are
level-matched with the same restrained loudness/peak policy and converted to 48 kHz
mono before their hashes and media metadata are written to the audition manifest.
Human timbre review retained these generation profiles but requested an explicit
pitch-preserving playback tempo of `0.88` for a calmer analyst delivery.

The worker seeds Python, NumPy, Torch, and CUDA (when selected), disables cuDNN
benchmarking, and requests deterministic algorithms. The narration plan, cue
placement, and manifest are deterministic. Neural audio is expected to be
repeatable for the pinned runtime/model/device, but bit-identical output across
different Torch builds, hardware, or device types is not guaranteed.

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
new fc006b.v1 audiovisual ContentRender + deterministic manifest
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

The initial technical backend was local eSpeak NG with voice `en-us`, default 165 WPM,
and one bounded retry at 185 WPM. English (`ContentItem.language == "en"`) is the
only supported language. The eSpeak voice validates orchestration, duration
measurement, captions, muxing, lifecycle, and provenance; it is not considered the
final production Magicscore voice. FC-006B retains it only for emergency diagnostics
and adds the isolated Chatterbox production candidate through the same boundary.
Safe tests use a deterministic fake WAV backend and do not require neural packages.

The earlier FC-006B statement that music was out of scope remains historical;
FC-007A.1 now adds approved stock music strictly downstream of narration planning.

Normal synthesis is fully local. Initial installation and the pinned model snapshot
download are operational setup steps, not render-time network TTS. No music,
ambience, or sound effect belongs to FC-006B.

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
text. Generic uppercase acronyms are spaced only in `NarrationCue.text` for speech,
while `caption_text` retains semantic forms such as `UTC`. Stored wording that contains prohibited certainty or betting language is
rejected rather than softened or reinterpreted.

Each phrase is synthesized separately and its WAV frame count is measured. Planned
character counts are never treated as duration. A cue must fit its own scene window.
If 165 WPM does not fit, an eSpeak backend that supports rate adjustment may retry exactly
once at 185 WPM. Remaining overrun raises `NarrationDoesNotFit`; audio is never
truncated and rates above 185 WPM are not permitted. Chatterbox does not map WPM to
generation. It generates once with the immutable profile, applies the approved
pitch-preserving FFmpeg `atempo=0.88` delivery policy, and then measures the actual
WAV. Neural speech is not sped back up to squeeze it into a scene. A proven overlong
cue may use a smaller deterministic presentation template containing only the same
stored facts; otherwise `NarrationDoesNotFit` is raised. Every applied playback
factor is recorded per cue in the manifest.

## Neural inference device

`NeuralVoiceConfig.device` explicitly selects `cpu` or `cuda`; CPU remains a
supported explicit configuration. The isolated worker validates
`torch.cuda.is_available()` before loading a CUDA model and fails with a controlled
error if CUDA was requested but unavailable. It never silently falls back from an
explicit CUDA request. Model tensors are verified on the requested device, while
offline cache controls and the pinned local model revision remain unchanged. Device,
GPU name, and observable CUDA peak-memory telemetry are returned through the worker
boundary for render provenance. Inference device selection does not change content,
caption, timing, or renderer semantics.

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
`magicscore_vertical/fc007b2.visual.v1` (with historical `fc005c.v1` and
`fc007a1.visual.v1` compatibility),
a safe existing local file, matching SHA-256,
1080x1920 H.264/yuv420p at 30 fps, positive matching duration, and no audio stream.

No schema change is needed. A sorted, stable JSON manifest records content identity,
source render ID/key/hash/renderer identity, final render key, backend/version,
voice/rates/language, complete measured cue timeline, timeline duration, audio hash,
caption hash, and final video hash. FC-006B additionally records the runtime package,
official model repository and commit, variant, device, profile, bounded generation
parameters, seed, and any tempo adjustment. It contains no absolute paths, credentials,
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

Every FC-007A.1 attempt is a new `ContentRender` with
`magicscore_vertical/fc007b2.av.v1`. Historical FC-006B/FC-007A.1 attempts retain
`fc006b.v1`. QUEUED advances to RENDERING and then SUCCEEDED or FAILED. Success
persists only validated final-media metadata and streaming SHA-256.
The `ContentItem` remains RENDERED throughout. No `PublicationJob` is created.

Failure keeps the attempted row auditable, clears fake artifact metadata, removes
partial FC-006 files, and leaves the successful FC-005C row/file untouched. A retry
uses a new render key. An equivalent already-successful render-key request returns
the existing success under the current idempotency convention.
