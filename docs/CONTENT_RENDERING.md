# Magicscore Vertical Content Rendering

## FC-007A format dispatch

The high-level render call validates `ContentItem.content_type` and dispatches its
semantic timeline through `content_engine.formats`. Callers do not choose a renderer
implementation. Prediction of the Day retains its FC-005C timeline; Match Preview,
Stat Battle, and Post-match Review provide format-specific scene plans to the same
motion/frame/FFmpeg engine.

FC-007A adds only general semantic roles: `STAT_COMPARISON`, `FINAL_SCORE`, and
`REVIEW_SIGNAL`. Stat scenes carry metric key/label, two values, unit, and
`lower_is_better`; review scenes carry market, exact pre-match probability, and
outcome state. Crests, parallax, football background, camera motion, light sweeps,
timing primitives, frame composition, and H.264/yuv420p encoding remain shared.

All four single-match formats require approved local crests for both canonical
teams. Descriptive stat bars use side semantic colors and are deliberately distinct
from probability bars. Correct/incorrect uses restrained local accents rather than
whole-frame green/red treatment.

FC-007A.1 retains this single frame compositor and selects a trusted immutable
presentation profile from canonical `content_type`. Cached local background families
are neon data/pitch, stadium floodlights, high-key analytical split grid, and
graphite scoreboard. The shared wordmark, typography, crest treatment, safe zones,
scene validation, and output contract do not vary. Motion profiles tune existing
algorithms rather than supplying renderer code. New silent attempts use renderer
version `fc007b2.visual.v1`. See [Content Presentation](CONTENT_PRESENTATION.md).

## Boundary and identity

FC-005C refines FC-005B at the presentation layer, retaining its resolved local
crest inputs and brighter football visual system while correcting its pacing. Its
factual input remains one persisted READY `ContentItem` whose item and
structured payload versions are both `content.v1`. It never changes match or signal
selection, probabilities, supporting signals, narrative text, or CTA.

```text
content.v1
    ↓ validation + human kickoff presentation
canonical team IDs → approved TeamCrestAsset resolution
    ↓
immutable Scene / Timeline + RenderAssetBundle
    ↓ pure absolute-time choreography
SceneMotionState + SceneEffectsState per frame
    ↓ local Pillow composition
consecutive PNG frames
    ↓ controlled FFmpeg
silent validated MP4
```

FC-005C attempts historically persisted `renderer_name=magicscore_vertical` and
`renderer_version=fc005c.v1`. FC-007A.1 visual attempts persist
`fc007b2.visual.v1`; existing `fc004.v1`, `fc005.v1`, `fc005b.v1`, `fc005c.v1`, and `fc007a1.visual.v1`
attempts remain historical. The caller-supplied render key remains idempotency
identity; retries use a new key.

Both canonical crests are mandatory. High-level orchestration resolves them through
the approved local asset layer before pure composition. The immutable
`RenderAssetBundle` is the only crest input to frame code. Rendering never downloads
an asset or calls a provider. See [Content Assets](CONTENT_ASSETS.md).

## Immutable timeline and absolute frame time

FC-005C preserves scene types and ordering with restored semantic reading time:

| Scene | Duration |
| --- | ---: |
| brand impact | 1,500 ms |
| match identity | 3,800 ms |
| primary signal | 5,000 ms |
| each supporting signal | 3,800 ms |
| match context (preview only) | 3,600 ms |
| CTA | 2,500 ms |

A prediction-free preview lasts 11,400 ms. Prediction of the Day lasts 12,800 ms
with only the primary signal and 20,400 ms with two supporting signals. Every
duration is integer-frame-aligned at 30 fps; 20,400 ms produces exactly 612 frames.

Motion never advances mutable animation state. Each frame derives an exact rational
timestamp from its integer index, then uses half-open scene ownership
`[start_ms, end_ms)`. A boundary frame belongs to the new scene and the final valid
frame is strictly before the timeline end.

## Motion and hierarchy

The core FC-005C design principle is: **Perceived dynamism comes primarily from
intra-scene motion, not shortened scene duration.** Entrance choreography completes
before an explicit stable reading interval. The deterministic final-state holds are
1,500 ms for match identity, 2,400 ms for the primary signal, 1,500 ms for each
supporting signal, and 1,000 ms for CTA. Transitions run inside scene heads and tails
without duplicate, missing, or overlapping timeline ownership.

`content_engine.rendering.motion` owns semantic fast/normal/slow, reveal, stagger,
and transition durations plus pure bounded easing roles. `SceneMotionState` contains
content reveal and probability state. Its typed `SceneEffectsState` contains
multi-depth parallax offsets, bounded camera scale, light-sweep and accent-border
progress, crest breathing and offset, procedural ball position, tactical dots, and
transition-edge progress. Both depend only on immutable `Scene` and scene-local
timestamp; there is no clock, randomness, particle state, shake, spin, glitch, or
flash.

The 1,500 ms opening combines MAGICSCORE, hook, accent sweep, pitch geometry, and a
short procedural football trajectory. The match scene stages large untinted
home and away crests with restrained 0.88→1.0 scale, opacity, and vertical entrance,
then team names, VS, competition, and kickoff. Three transition roles—pitch-line
wipe, surface slide, and accent sweep—maintain continuity without fast cuts.

The probability animation is presentation-only. Current bar value is stored payload
probability multiplied by a 1,200 ms eased reveal; it cannot exceed the payload
value and ends exactly at it. Whole percentage uses deterministic half-up rounding.
The primary bar then remains exact and stable for 2,400 ms before its exit tail.

## Visual system and football language

`content_engine.rendering.design` owns an energetic dark-first palette: deep navy,
brighter elevated blue surfaces, cool white, electric cyan/aqua, vivid violet, and
restrained football green. Semantic text roles preserve primary > supporting >
context hierarchy and high contrast.

Procedural composition includes touchlines, halfway line, center circle, penalty
areas, goal geometry, corner arcs, a translating tactical/data grid, four decorative
fixed-path tactical nodes, elevated surfaces, animated borders, restrained light
sweeps, and a minimal football following quadratic Bézier trajectories. Background,
grid, surface, crest, and text layers move at progressively smaller magnitudes;
camera drift remains within 1.000–1.018 scale. Crests preserve original RGBA
colors and aspect ratio inside restrained surface containers. There is no broadcast
footage, stock imagery, team photography, or browser rendering.

Team-specific signals use one smaller crest only when structured signal `team`
exactly matches a match team. Neutral or insufficiently structured markets show
both; label text is never parsed to guess association.

Text is measured, wrapped, and reduced within the global vertical-social safe frame.
Crests retain a bounded 1.000–1.015 breathing scale, ±4 px drift, and low-intensity
glow after entrance. They never spin, flip, bounce, tint, or distort. Crests, team
names, probability, CTA, and their transforms remain in that safe region.

## Kickoff presentation context

Canonical timezone-aware ISO kickoff remains unchanged in `content.v1`. Rendering
uses `RenderPresentationContext(timezone="UTC")` by default and `zoneinfo.ZoneInfo`
for an explicitly supplied IANA timezone. Video text is concise and unambiguous:
`1 Sep • 18:30 UTC`, or `1 Sep • 21:30 Kyiv` with `Europe/Kyiv`. Raw ISO, numeric-only
dates, raw offsets, machine/venue timezone inference, and relative words such as
“tonight” are excluded.

## Frames, media validation, and artifacts

FC-005C generates every 1080×1920 frame at 30 fps. One render-local `FrameRenderer`
caches the static gradient, ambient/pitch/grid primitives, quantized camera variants,
decoded crest sources, resized crest variants, fonts, and fitted layout; no mutable
state crosses attempts. Crest files are decoded once per team per render. Frames use
an OS temporary directory removed on success or failure. Ordinary outputs retain the relative
`artifacts/content/renders/YYYY/MM/` contract; review demos are copied to the
Git-ignored `artifacts/content/demo/` directory.

The media boundary uses argument-list subprocess calls, `shell=False`, bounded
timeouts, disabled interactive input, local-file protocol whitelist, fixed frame
names, and an exact frame limit. FFmpeg emits silent H.264, 1080×1920, 30 fps,
`yuv420p` MP4. ffprobe validates dimensions, codec, rate, pixel format, zero audio,
and duration within the existing 2 ms tolerance. Metadata and streaming SHA-256 are
persisted only after validation; failure removes partial output and leaves the item
rerenderable.

FC-005C contains no audio, TTS, music, sound effects, or word-timed captions. Its
silent output is the immutable visual source for the separate FC-006 finishing
stage:

```text
content.v1
    ↓ FC-005C deterministic motion
silent ContentRender (preserved)
    ↓ FC-006 local narration + phrase ASS captions
new H.264/AAC audiovisual ContentRender
```

FC-006 does not modify scene durations or frame choreography. It validates and
references one explicit source render, builds an exact-duration audio timeline,
burns captions, and writes a new render plus operational provenance manifest. The
motion renderer remains deterministic and reusable without voice. See
[Magicscore Voiceover and Captions](CONTENT_AUDIO.md).
