# Magicscore Graphic Content Engine

## Purpose and boundary

GC-001 adds a static graphic presentation consumer downstream of canonical football,
persisted prediction provenance, and `ContentItem`. It does not extend the video
format family and does not use the video timeline, scenes, motion state, FFmpeg,
audio, captions, TTS, or music stack.

```text
canonical football data
        ↓
exact persisted PredictionSnapshot
        ↓
prediction_of_day ContentItem (content.v1)
        ↓
Graphic Content Engine
        ↓
approved local TeamCrestAsset resolution
        ↓
deterministic Pillow composition
        ├── POST  1080 × 1350 PNG
        └── STORY 1080 × 1920 PNG
```

Graphics are a downstream presentation layer. They never call API-Football,
SofaScore, OddsPapi, another provider, a prediction engine, an LLM, Chatterbox, or a
social API. They do not download or generate imagery and do not change canonical or
raw data.

## Video content feature freeze

The new-video-format phase is feature-frozen. Existing video formats remain
supported, but GC tasks do not add video formats. Round in 60 final production audio
is deferred; that operational finishing work does not architecturally block static
graphics.

## Graphic surfaces

`GraphicSurface` contains the complete immutable V1 surface set:

| Surface | Dimensions | Aspect | V1 output |
| --- | ---: | ---: | --- |
| `POST` (`post`) | 1080 × 1350 | 4:5 | PNG |
| `STORY` (`story`) | 1080 × 1920 | 9:16 | PNG |

Callers select a surface, never dimensions. Landscape, square, and arbitrary custom
dimensions fail closed. Each surface has an immutable
`GraphicPresentationProfile` with explicit safe margins and independently composed
content regions. STORY is therefore not a scaled or stretched POST.

## Presentation profile

The static profile describes only still-image concerns: canvas and safe bounds,
brand and title hierarchy, competition and kickoff positions, crest and team-name
regions, the prediction panel, probability emphasis, and CTA placement. It reuses
the visual color portion of the established Magicscore Prediction of the Day identity
and the existing deterministic local font helper. It does not expose animation,
timing, camera, audio, caption, or music controls.

The initial visual system is a bright, high-contrast midnight/cyan/violet football
analytics card. Decorative geometry remains subordinate to match identity and the
prediction. Untinted approved crests, measured typography, a restrained prediction
surface, and whitespace are composed specifically for still-image reading.

## V1 format: Prediction Card

GC-001 supports exactly `prediction_of_day`. Any other `ContentItem.content_type`
raises a controlled unsupported-format error. The renderer displays:

- MAGICSCORE and Prediction of the Day identity;
- persisted competition and human-readable UTC kickoff;
- both persisted team names and both canonical approved local crests;
- the first stored prediction signal as the main prediction;
- that signal's exact stored decimal formatted as a whole percentage with half-up
  rounding; and
- the persisted content CTA.

No secondary signal is selected and no stronger or newer market is searched during
rendering. Prohibited certainty language and control-character contamination fail
before composition.

## Data and provenance boundary

The renderer accepts a persisted `ContentItem`, reloads it with its direct
`primary_match` and `prediction_snapshot` relationships, and validates the complete
`content.v1` identity. The payload match ID and prediction snapshot ID must equal the
direct relational provenance. The pinned snapshot must belong to the pinned match.

The presentation facts and ordered first signal come from the stored `ContentItem`
payload. The canonical match supplies team IDs solely for approved crest resolution.
The renderer never reads `PredictionPublication`, so a later official-publication
change cannot alter an existing card's prediction. A persisted `GraphicRender`, like
a video render attempt, locks match and snapshot provenance against later mutation.

## Assets

Both teams require an approved, `READY`, local PNG through the existing
`TeamCrestAsset` resolver. Resolution validates the safe path, stored SHA-256,
dimensions, PNG format, RGBA mode, and usage approval. A missing, unapproved,
modified, unsafe, or undecodable crest is a controlled failure. There is no network
fallback and no production placeholder. Synthetic local crests are allowed only in
tests and demo generation.

## Text fitting and safe zones

POST uses fixed margins of 72 px left/right, 64 px top, and 72 px bottom. STORY uses
76 px left/right, 112 px top, and 132 px bottom. Every content-bearing rectangle is
validated inside those bounds when immutable profiles are constructed.

Text is measured with the existing local DejaVu Sans-compatible font policy. Team
names may reduce deterministically and wrap to two lines. Competition, kickoff,
prediction, probability, brand, and CTA each have explicit line and minimum-size
limits. Text that cannot fit raises a controlled layout error; it is never cropped or
silently truncated.

## Render lifecycle and artifact contract

The synchronous entry point is:

```python
render_graphic(content_item, surface=GraphicSurface.POST)
render_graphic(content_item, surface=GraphicSurface.STORY)
```

The lifecycle is:

1. validate the surface and reload the persisted content with pinned provenance;
2. validate `prediction_of_day` and its stored primary signal;
3. resolve and verify both approved local crests;
4. select the immutable surface profile and build measured layout;
5. compose one RGB image and encode deterministic PNG bytes without metadata;
6. decode-check PNG mode and exact dimensions;
7. calculate SHA-256 and file size;
8. write through an atomic local-file replacement boundary; and
9. persist or reuse the equivalent `GraphicRender` metadata row.

The structured result includes content key, surface, absolute resolved output path,
relative logical artifact path, dimensions, PNG format, renderer name and version,
SHA-256, file size, deterministic render key, pinned snapshot ID, and
`GraphicRender` ID.

`GraphicRender` is intentionally additive and distinct from `ContentRender`.
`ContentRender` currently models vertical video attempts and carries video lifecycle,
FPS, duration, and publication semantics. `GraphicRender` stores only static artifact
identity and metadata:

```text
content_item, render_key, surface, artifact_path,
width, height, format, sha256, file_size_bytes,
renderer_name, renderer_version, created_at
```

The additive `content_engine` migration must not be applied to production by GC-001.

## Artifact paths and idempotency

All paths are normalized relative logical paths below:

```text
artifacts/content/graphics/
```

Ordinary output is grouped by surface. Synthetic review files live under
`artifacts/content/graphics/demo/`. The entire graphic artifact root is ignored by
Git; generated PNGs are never committed.

The render identity hashes the content ID/key, complete stored payload and payload
version, exact pinned snapshot ID, surface, renderer identity, and both verified
crest hashes. The same inputs on the same supported runtime produce identical PNG
bytes and SHA-256. There are no clocks, random values, external resources, or image
metadata in composition. Repeating the same render reuses one metadata row and the
same bytes. An occupied requested path with different bytes fails instead of
silently overwriting another artifact.

## Future carousel architecture

Carousel is documented but not implemented. A future carousel surface should own an
immutable ordered collection of independently validated slide profiles and return an
ordered artifact manifest. Each slide should retain the same provenance, safe-path,
asset-approval, text-fit, and deterministic-byte guarantees. It must not be modeled
as video frames or as an animation timeline.

Planned work, in order:

1. GC-002 — Match Preview Card
2. GC-003 — Stat Battle Card
3. GC-004 — Weekend Radar Carousel
4. GC-005 — Round Results Carousel

Only after those tasks should new graphic-native formats be considered.
