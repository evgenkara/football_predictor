# Magicscore Graphic Content Engine

## Purpose and boundary

GC-001 established, GC-002/GC-003 extended, and GC-004 adds an ordered-carousel
artifact family to a static graphic presentation consumer
downstream of canonical football, persisted content provenance, and `ContentItem`.
It does not extend the video
format family and does not use the video timeline, scenes, motion state, FFmpeg,
audio, captions, TTS, or music stack.

```text
canonical football data
        ↓
persisted Match and optional pinned PredictionSnapshot
        ↓
supported ContentItem (content.v1)
        ↓
graphic format adapter and validated DTO
        ↓
format/surface presentation profile and layout builder
        ↓
shared deterministic Pillow compositor
        ↓
approved local TeamCrestAsset resolution
        ↓
deterministic Pillow composition
        ├── single image: POST  1080 × 1350 PNG
        ├── single image: STORY 1080 × 1920 PNG
        └── carousel: ordered 1080 × 1350 PNG slides + JSON manifest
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

The static profile registry is keyed by content type and surface and describes only
still-image concerns: canvas and safe bounds,
brand and title hierarchy, competition and kickoff positions, crest and team-name
regions, the prediction panel, probability emphasis, and CTA placement. It reuses
the visual color portion of the established Magicscore Prediction of the Day identity
and the existing deterministic local font helper. It does not expose animation,
timing, camera, audio, caption, or music controls.

Prediction Card retains its bright, high-contrast midnight/cyan/violet football
analytics card. Decorative geometry remains subordinate to match identity and the
prediction. Untinted approved crests, measured typography, a restrained prediction
surface, and whitespace are composed specifically for still-image reading.

Match Preview uses immutable `match_preview_post.v1` and
`match_preview_story.v1` profiles derived from the established `stadium_night`
visual identity: royal and deep blue, stadium gold, sky blue, white, and deep navy.
Its large matchday fixture lockup, restrained pitch geometry, and context panel are
structurally distinct from Prediction Card. The STORY profile has a true vertical
home/VS/away hierarchy; it is not a stretched POST.

Stat Battle uses immutable `stat_battle_post.v1` and `stat_battle_story.v1`
profiles derived from the established high-key `comparison_lab` identity: ice-white
surfaces, cobalt home accents, coral away accents, dark editorial text, and a
restrained orthogonal technical grid. Its central hierarchy is a balanced team
split followed by four horizontal comparison modules. POST compacts those modules
for feed reading; STORY gives the crest header and each module independently taller
vertical geometry. Neither surface scales the other, and neither reuses the dark
Prediction Card or stadium Match Preview composition.

## Supported single-image formats

The format-adapter registry supports exactly:

- `prediction_of_day` — Prediction Card (`prediction_card_post.v1` and
  `prediction_card_story.v1`); and
- `match_preview` — Match Preview Card (`match_preview_post.v1` and
  `match_preview_story.v1`); and
- `stat_battle` — Stat Battle Card (`stat_battle_post.v1` and
  `stat_battle_story.v1`).

Any other `ContentItem.content_type` raises a controlled unsupported-format error.
Prediction Card displays:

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

Match Preview displays MAGICSCORE, Match Preview identity, the persisted tournament,
human-readable kickoff, both persisted team names, both canonical approved local
crests, VS, and the persisted CTA. Its additional panel is limited to the exact
persisted `context` narrative text and, when present, the exact persisted
`primary_signal` narrative text. The context `tournament` fact must match the payload
match tournament. A displayed primary-signal section must carry a
`prediction_signal` fact matching the sole stored preview signal and its snapshot
must match relational provenance. A preview without stored prediction provenance
shows no model signal or probability.

Stat Battle displays MAGICSCORE, Stat Battle identity, the persisted competition
and kickoff, both persisted team names, both canonical approved local crests, all
four fixed and ordered Stat Battle v1 metrics, both persisted values for each
metric, and the persisted CTA. The exact metric contract is:

| Order | Key | Label | Unit | Lower is better |
| ---: | --- | --- | --- | --- |
| 1 | `points_per_match` | `POINTS PER MATCH` | `decimal` | no |
| 2 | `goals_scored_per_match` | `GOALS SCORED / MATCH` | `decimal` | no |
| 3 | `goals_conceded_per_match` | `GOALS CONCEDED / MATCH` | `decimal` | yes |
| 4 | `win_rate` | `WIN RATE` | `percent` | no |

These metrics come only from the persisted `stat_battle` namespace. That namespace
also pins `window = 5`, the
`overall_last_completed_before_kickoff` history policy, exact home/away sample
sizes, and 3–5 source-result records per side. Each source record contains
`match_id`, timezone-aware `kickoff_at`, `status = finished`, non-negative integer
`goals_for` / `goals_against`, and points in `{0, 1, 3}`. The shared governed Stat
Battle validator recomputes the one-decimal metric values from those persisted
source records and rejects mismatches. The graphic renderer does not query match
statistics or recalculate/select form from canonical data.

Within each metric only, both bars share the same track width and the larger
persisted value becomes the local visual reference. The other bar is proportional
to it; equal values remain equal, and two zero values produce equal empty tracks.
This is a pair-local visual comparison, not analytical normalization and not a
claim about a universal or league maximum. Decimal and percentage rendering follows
the governed `unit`; labels are never inspected to guess a type.

## Data and provenance boundary

The renderer accepts a persisted `ContentItem`, reloads it with its direct
`primary_match` and optional `prediction_snapshot` relationships, selects a registered
format adapter, and validates the complete `content.v1` identity. The payload match
ID must equal direct relational provenance. Stat Battle additionally requires its
persisted team names to match the home/away identities on that pinned match. When a
Match Preview payload contains a
prediction, the payload snapshot ID must equal the pinned relation and the pinned
snapshot must belong to the pinned match. Payload and relational prediction
provenance must either both exist or both be absent. Stat Battle v1 has no
`PredictionSnapshot` provenance and rejects either a snapshot relation or a
prediction payload namespace rather than introducing prediction inference.

All presentation facts come from the stored `ContentItem` payload. The canonical
match supplies team IDs for approved crest resolution and, for Stat Battle, the
pinned home/away identity cross-check. The renderer never
reads `PredictionPublication`, so later publication changes cannot alter a card. A
persisted `GraphicRender`, like a video render attempt, locks match and snapshot
provenance against later mutation.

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

Stat Battle metric labels and values have independent measured regions within each
governed comparison row. The longest v1 label, `GOALS CONCEDED / MATCH`, is covered
by the same deterministic fit guarantee. Four metrics exactly fill both v1 profile
capacities; missing, reordered, duplicated, additional, or arbitrarily selected
metrics fail closed rather than being dropped.

## Render lifecycle and artifact contract

The synchronous entry point is:

```python
render_graphic(content_item, surface=GraphicSurface.POST)
render_graphic(content_item, surface=GraphicSurface.STORY)
```

The lifecycle is:

1. validate the surface and reload the persisted content with pinned provenance;
2. dispatch through the fail-closed graphic-format registry and validate the exact
   stored format contract;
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

The additive `content_engine` migrations introduced by GC-001, GC-004, and GC-005
must not be applied to production as part of their implementation tasks.

## Single-image and carousel boundary

`GraphicRender` continues to mean exactly one static image. Its public entry point,
`render_graphic(...)`, continues to return one `GraphicRenderResult` for POST or
STORY. Carousel semantics are not encoded into its surface or metadata.

The shared carousel subsystem exposes the separate public entry point:

```python
render_carousel(content_item)
```

It returns one `CarouselRenderResult` containing an ordered tuple of
`CarouselSlideResult` values and one manifest identity. V1 exposes only the fixed
`CarouselSurface.POST` (`carousel_post`) surface at 1080 × 1350. It has no STORY or
arbitrary-dimension mode. A slide is a static carousel member, never a video frame;
the package has no scenes, timeline, FPS, duration, motion, FFmpeg, audio, music,
TTS, or caption contract.

Carousel dispatch uses one explicit immutable format-adapter registry. It supports
exactly `weekend_radar` and `round_in_60`; any third content type fails closed.
Both products share validation, approved-crest resolution, render identity, PNG
encoding, atomic staging, persistence, and the `carousel.v1` manifest rather than
implementing separate carousel engines.

## Weekend Radar carousel

Weekend Radar consumes only a persisted `ContentItem` with
`content_type = weekend_radar`. The exact persisted `content.v1` namespace contains:

- the configured IANA `timezone`, canonical Friday-noon `weekend_start`, and
  Monday-midnight `weekend_end`;
- three to five `matches`, stored strongest first with exact ranks `1..N`;
- for every match: canonical match/home/away IDs, persisted home/away/tournament
  text, canonical kickoff, optional pinned snapshot ID, ranking score, and the six
  fixed ranking factors; and
- an optional signal containing exact market, label, probability, and the same
  pinned snapshot ID.

Ranking scores and factors remain audit input and are never recalculated or shown as
a newly inferred narrative. Rendering validates the payload through the governed
Weekend Radar validator, then cross-checks every payload entry against ordered
`ContentMatchProvenance`. It never invokes the selector, reads `MatchStatistics` or
`RoundFacts`, queries `PredictionPublication`, chooses a new snapshot, or calculates
a new probability.

Source order stays rank #1 first. Swipe presentation alone reverses match traversal:

```text
cover → rank #N → ... → rank #2 → rank #1 → CTA
```

Thus slide count is always `match_count + 2`: five, six, or seven slides for three,
four, or five matches respectively. Missing rankings are not padded. Rank #1 uses
the deterministic `top_fixture` role and `TOP FIXTURE` editorial treatment; it does
not make a betting-certainty claim.

The immutable static slide profiles are:

| Role | Profile | Purpose |
| --- | --- | --- |
| `cover` | `weekend_radar_cover.v1` | concept, match count, weekend, swipe cue |
| `match` | `weekend_radar_match.v1` | ranks #N through #2 |
| `top_fixture` | `weekend_radar_top_match.v1` | rank #1 editorial emphasis |
| `cta` | `weekend_radar_cta.v1` | persisted Magicscore close |

All use fixed 4:5 safe geometry and the existing `weekend_guide` forest/dark-teal,
chartreuse, ivory, and orange visual identity. Rank-dependent line weight and accent
are deterministic. Every match shows rank, competition, formatted persisted
kickoff, both persisted team names, VS, and both approved canonical crests. When an
optional signal exists, its exact stored label and probability are displayed; an
absent signal is not replaced by an inferred one.

## Round Results carousel

Round Results consumes only a persisted, render-compatible `ContentItem` with
`content_type = round_in_60`. Eligibility remains upstream in the existing Round in
60 selection and generation workflow. Rendering does not invoke
`RoundFactsService`, rediscover round members, select a prediction publication, or
recalculate round facts. The governed `content.v1` validator and ordered
`ContentMatchProvenance` cross-check form the presentation boundary.

The carousel uses the exact stored tournament/season/round identity, terminal
counts, aggregates, ordered results, factual highlight references, and CTA. Result
order remains kickoff ascending then canonical Match ID ascending, as resolved and
persisted by Round in 60. Each result row shows both approved crests, both persisted
team names, and the exact non-null stored score. Provider IDs, standings, table
impact, prediction/upset analysis, fabricated statuses, and awarded or walkover
score interpretation are absent.

The fixed slide rhythm is:

```text
cover → summary → one or more result boards → highlights → CTA
```

Result pagination uses the deterministic `paginate_results(...)` helper and a
governed maximum of five rows per 1080 × 1350 board. It preserves order, creates no
empty page, and neither drops nor duplicates a result. Thus 5, 6, and 10 results
produce 1, 2, and 2 result boards respectively; a ten-result round produces six
slides overall rather than one slide per match.

The immutable Round Results profiles are:

| Role | Profile | Purpose |
| --- | --- | --- |
| `cover` | `round_results_cover.v1` | competition, round, goals/results, terminal exceptions, swipe cue |
| `summary` | `round_results_summary.v1` | exact total goals, home/away wins, draws, clean-sheet wins |
| `result_board` | `round_results_board.v1` | up to five ordered factual score rows |
| `highlights` | `round_results_highlights.v1` | persisted biggest winning margin when present and highest-scoring match |
| `cta` | `round_results_cta.v1` | exact persisted CTA within the Magicscore close |

Its identity is the static derivative of the existing `round_recap` broadcast
theme: midnight charcoal, broadcast green, bright white, scoreboard amber, and
restrained red. Horizontal broadcast bands, score wells, compact crest positions,
and result panels distinguish it from Weekend Radar's forest/chartreuse editorial
magazine treatment.

A closed eligible round with nine valid results and one postponed member remains a
valid carousel. It says `9 RESULTS` and `1 POSTPONED` on factual summary surfaces,
renders nine score rows, and never creates a score for the postponed member. The
same exact-count policy applies to persisted cancelled, abandoned, awarded, and
walkover terminal members. It never claims that all expected fixtures were played.

## Carousel persistence and manifest

The additive carousel persistence boundary is:

```text
CarouselRender
  └── ordered CarouselSlideRender rows
        └── ordered CarouselSlideMatchProvenance rows
```

`CarouselRender` owns one content item, deterministic render key, carousel format,
slide count, manifest path/hash/size, and renderer identity. `CarouselSlideRender`
owns unique ordered position, governed role, optional legacy canonical protected
Match and rank for Weekend Radar match roles, PNG path/dimensions/hash/size, and
format. `CarouselSlideMatchProvenance` is the normalized ordered match set visibly
represented by a slide. It supports zero matches for cover/summary/CTA, multiple
matches for result boards and highlights, unique slide/match identity, and
`PROTECT` for canonical Match. No arbitrary single Match is attached to a
multi-match slide. Deleting a parent carousel cascades only to subordinate carousel
metadata; canonical ContentItem and Match relationships use `PROTECT`. The presence
of a carousel render locks content match provenance just as existing graphic/video
rendering does.

Production output defaults below:

```text
artifacts/content/graphics/carousels/<content-and-render-identity>/
```

Filenames are `00-cover.png`, ordered `NN-rank-R.png`, final `NN-cta.png`, and
`manifest.json`. The deterministic UTF-8 JSON manifest uses sorted keys and compact
separators plus one terminal newline. It includes version, content key/item ID,
carousel format, renderer name/version, surface, slide count, and for each ordered
slide its position, role, optional rank/match ID or ordered `match_ids`, path,
dimensions, PNG format, SHA-256, and byte size. No render timestamp enters its
content body. The manifest's
SHA-256 and size are stored on `CarouselRender`.

## Carousel atomicity and determinism

Before any final carousel metadata is written, the renderer validates the complete
persisted payload and provenance, resolves and verifies every required crest,
composes every slide in memory, deterministic-encodes and decode-checks every PNG,
and prepares the manifest. One missing or unsafe crest fails the whole attempt.

Files are prepared in a temporary sibling staging directory. Existing target bytes
are checked before promotion; a mismatch fails closed. Final slides are promoted in
order and the manifest is promoted last inside the database transaction that creates
or verifies the parent and every child row. Newly promoted files are removed if the
operation fails. A composition failure therefore produces no complete carousel row,
no slide rows, and no misleading manifest.

Identity covers the exact stored payload/version, content identity, ordered match
and pinned-snapshot provenance, all verified crest hashes, surface, immutable
profile keys/hierarchies, renderer name/version, and selected logical directory.
Repeating the same render produces identical ordered PNG bytes/hashes, manifest
bytes/hash, render key, and persisted metadata, and reuses the existing rows.

## Artifact paths and idempotency

All paths are normalized relative logical paths below:

```text
artifacts/content/graphics/
```

Ordinary output is grouped by surface. Synthetic review files live under
`artifacts/content/graphics/demo/`. The entire graphic artifact root is ignored by
Git; generated PNGs are never committed.

The render identity hashes the content ID/key, complete stored payload and payload
version, optional exact pinned snapshot ID, content-bearing format/profile identity,
static theme key, central hierarchy key, surface, renderer identity, and both
verified crest hashes. Prediction Card, Match Preview, and Stat Battle therefore cannot collide
even for the same match, and a profile-version change invalidates identity. The same
inputs on the same supported runtime produce identical PNG bytes and SHA-256. There
are no clocks, random values, external resources, or image metadata in composition.
Repeating the same render reuses one metadata row and the same bytes. An occupied
requested path with different bytes fails instead of silently overwriting another
artifact.

## Initial graphic phase status

The planned initial Graphic Content Engine roadmap is complete:

- Prediction Card;
- Match Preview Card;
- Stat Battle Card;
- Weekend Radar Carousel; and
- Round Results Carousel.

No GC-006 format is implied. The next safe phase is review of actual outputs,
publishing workflow, scheduling/distribution, and production asset readiness.
The internal artifact-pinning, approval, and scheduling foundation is documented in
[Content Publishing Queue](CONTENT_PUBLISHING_ARCHITECTURE.md); it does not add or
redesign a graphic format.
