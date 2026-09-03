# Magicscore Content Engine Architecture

## Static graphic presentation

GC-001 adds a sibling output path downstream of the existing `ContentItem` contract:

```text
prediction_of_day ContentItem + pinned PredictionSnapshot
        ↓
Graphic Content Engine + approved TeamCrestAsset resolution
        ├── POST 1080×1350 PNG
        └── STORY 1080×1920 PNG
```

Static graphics use their own immutable surfaces, presentation profiles, Pillow
composition, artifact paths, and `GraphicRender` metadata. They do not use the video
scene/timeline, FFmpeg, motion, audio, or caption layers, and they do not change
football or prediction behavior. See
[Graphic Content Engine](GRAPHIC_CONTENT_ARCHITECTURE.md).

The new-video-format phase is feature-frozen. Existing video formats remain
supported; Round in 60 final production audio remains deferred and does not block
graphic output work.

## Purpose and boundary

FC-007A adds an explicit single-match format registry downstream of opportunity
selection. Prediction of the Day, Match Preview, Stat Battle, and the canonically
named `post_match_recap` (presented as Post-match Review) share the existing
ContentItem, renderer, asset, TTS, caption, and render-lifecycle infrastructure.
Format definitions own validation, semantic scenes, and narration dispatch without
performing ORM reads. See [Single-Match Content Formats](CONTENT_FORMATS.md).

FC-007A.1 adds a schema-free presentation registry and approved stock-music manifest
boundary between canonical format dispatch
and the shared media stack. Visual, motion, and music identity remain trusted
application code and do not alter content.v1 or upstream football/prediction
provenance. See [Content Presentation](CONTENT_PRESENTATION.md).

FC-007B.1 adds the shared ordered relational provenance foundation required before
any multi-match format is built. `ContentMatchProvenance` pins each canonical Match
and optional exact PredictionSnapshot in an explicit zero-based order. See
[Multi-Match Content Provenance](CONTENT_MULTI_MATCH.md).

```text
Content opportunity
   ├─ Prediction of the Day
   ├─ Match Preview
   ├─ Stat Battle
   └─ Post-match Review
             ↓
       Format Registry
             ↓
  shared renderer / shared voice
```

FC-001 establishes a durable, provider-neutral foundation for automated Magicscore
football content. The `content_engine` Django application owns content definitions,
render-attempt metadata, publication-job metadata, validation, and orchestration
boundaries. It does not render media, generate scripts, call language or speech
models, contact social platforms, collect football data, or execute predictions.

The dependency direction is downstream-only:

```text
football (canonical entities)
        ↓
predictions (persisted internal snapshots and official selection)
        ↓
content_engine (content provenance and workflow persistence)
        ↓
renderer (future)
        ↓
publication adapters (future)
```

`football` remains the canonical football domain. `predictions` remains the owner of
prediction execution, persistence, and official publication selection. The Content
Engine reads those layers; it never becomes a football data source or prediction
engine.

The implemented downstream presentation path now keeps structured facts and media
finishing distinct:

```text
READY content.v1
        ↓ deterministic motion render
silent visual ContentRender
        ↓ local voice/caption synchronization
final audiovisual ContentRender
        ↓
future publication pipeline (not implemented by FC-006)
```

Voiceover and captions read only stored content and the immutable scene timeline.
They do not become a football, prediction, provider, or text-generation boundary.
See [Magicscore Voiceover and Captions](CONTENT_AUDIO.md).

## Canonical identity and provenance

`ContentItem.content_key` is the stable application identity supplied by its caller.
It is independent of database primary keys, filenames, provider fixture IDs, and
social post IDs. Future opportunity selection may define deterministic keys without
changing this persistence contract.

A content item may reference:

- `primary_match`: nullable `PROTECT` foreign key to canonical `football.Match`;
- `prediction_snapshot`: nullable `PROTECT` foreign key to the exact immutable
  `predictions.PredictionSnapshot` used to make the content.

Multi-match content additionally uses `ContentMatchProvenance`, with one row per
canonical source match. Each row stores an explicit nonnegative `position` and an
optional direct pointer to the exact immutable prediction snapshot used for that
match. `(content_item, position)` and `(content_item, match)` are unique, so order is
deterministic and one canonical match cannot silently appear twice. Relational rows,
not JSON IDs, are the authority for multi-match source identity.

Both are nullable because daily collections and broader data stories may not have a
single primary match, and not every content type uses a prediction. When both are
present, the snapshot must belong to the primary match. Provider IDs, raw provider
responses, `ApiFootballPredictionSnapshot`, and `ProspectiveBet` are not content
provenance.

The snapshot reference is deliberately direct. `PredictionPublication` is a mutable
pointer to the currently official snapshot; it is not historical prediction
identity. If that pointer later selects a replacement, existing content continues to
identify the exact earlier snapshot from which it was generated.

Draft content can be edited. Source match and prediction identity are provenance,
however, and must not silently change after rendering begins. The model rejects a
source change once a render attempt exists or the stored item has entered a
rendering-or-later lifecycle state. Renderer outputs are separate rows rather than
mutable fields on `ContentItem`. Bulk database operations can bypass Django model
validation and are not an authorized content workflow.

The same lifecycle boundary governs ordered multi-match provenance. Draft and ready
items without a render attempt may atomically set or revise their complete ordered
source list. Once rendering begins, or any render-attempt row exists, supported
services reject attachment, replacement, reordering, and deletion. The write service
locks the ContentItem, validates every typed input before changing any row, and
replaces the editable collection inside one transaction. Read paths receive explicit
position order with canonical match relationships and pinned snapshots preloaded.

Existing single-match `primary_match` and `prediction_snapshot` fields remain the
contract for Prediction of the Day, Match Preview, Stat Battle, and Post-match
Review. No historical ContentItem is backfilled into the new relation.

## Official-prediction-only rule

Prediction-backed creation follows one path:

```text
canonical football.Match
        ↓
predictions.services.snapshots.get_official_prediction_snapshot
        ↓
exact persisted PredictionSnapshot reference
        ↓
validated ContentItem
```

The service does not query `PredictionPublication` itself; it reuses the established
prediction application/service boundary. When no official snapshot exists, it raises
the controlled `OfficialPredictionUnavailable` domain exception and writes nothing.
It never falls back to API-Football predictions, betting records, other unpublished
snapshots, or on-demand inference.

## Content Opportunity Selector

FC-002 adds a read-only application/domain selector under
`content_engine.opportunities`. A `ContentOpportunity` is an immutable, ephemeral
value object meaning that Magicscore could create one content type for one canonical
match. It is not a Django model and is never persisted. Selection creates no
`ContentItem`, `ContentRender`, or `PublicationJob`, changes no football or prediction
row, runs no inference, contacts no provider or social service, and generates no
text or media.

The initial selectable content types are `match_preview` and
`prediction_of_day`. A match preview requires:

- a persisted canonical `football.Match` with known kickoff, home team, away team,
  and tournament;
- `start_at <= kickoff < end_at` and `kickoff > now`, using explicit timezone-aware
  inputs normalized to UTC; and
- a stored status that normalizes to `scheduled`.

The accepted scheduled aliases are the canonical/public status service's
case-insensitive, whitespace-trimmed values: `scheduled`, `notstarted`,
`not_started`, `not started`, `ns`, and `tbd`. Consequently finished, cancelled,
abandoned, walkover, awarded, postponed, live, interrupted, suspended, and unknown
statuses do not qualify for pre-match content. Callers choose the evaluation window;
the selector does not embed a global 24-hour product window.

Prediction of the Day has all preview requirements and additionally requires the
current `PredictionPublication` to reference a valid official internal
`PredictionSnapshot` for that match, with a timezone-aware data cutoff strictly
before kickoff and at least one valid `markets.v1` probability group. An unpublished
internal snapshot, `ApiFootballPredictionSnapshot`, and `ProspectiveBet` never
qualify. Preview scoring may use an official prediction when present, but prediction
availability is not preview eligibility.

### Features and signal counting

The immutable feature object exposes these deterministic values:

- `time_proximity` (`0.0..1.0`): `1.0` through 6 hours, `0.8` over 6 through
  12 hours, `0.6` over 12 through 24 hours, and `0.3` beyond 24 hours;
- `prediction_available` (`0.0` or `1.0`): whether a valid current official
  snapshot contributed;
- `prediction_strength` (`0.0..1.0`): the mean, across published probability
  groups, of the largest probability minus the second-largest probability;
- `prediction_market_count` (non-negative integer): one signal for 1X2, one for
  BTTS, one for each total-goals line, and one for each team-total side/line;
- `market_coverage` (`0.0..1.0`): signal count divided by four, reaching but never
  exceeding `1.0`; four publishable signals are the initial full-breadth reference;
- `competition_priority` (`0.0..1.0`): caller override by canonical Tournament ID,
  otherwise the neutral `0.5` default; and
- `data_completeness` (`0.0..1.0`): the available fraction of home team, away team,
  tournament, and kickoff.

The existing prediction market validator remains the schema authority. The selector
does not fabricate missing namespaces, lines, or probabilities, and malformed
official payloads do not contribute or qualify. Provider identity is never a feature.

`prediction_strength` is a content-ranking distinctiveness heuristic. It is not
football prediction confidence, is not stored as confidence, and does not change the
meaning of the persisted probability API. Multiple valid groups affect breadth and
their separations jointly affect the signal heuristic.

### Scoring and explanation

For a feature value `f_i` and explicit weight `w_i`, the score and numeric reason
components are:

```text
component_i = f_i * w_i
content_score = sum(component_i)
```

The initial weight profiles, each summing to exactly `1.0`, are:

| Feature | Match Preview | Prediction of the Day |
| --- | ---: | ---: |
| time proximity | 0.35 | 0.20 |
| prediction available | 0.10 | 0.00 |
| prediction strength | 0.05 | 0.35 |
| market coverage | 0.05 | 0.25 |
| competition priority | 0.20 | 0.15 |
| data completeness | 0.25 | 0.05 |

The result is in `0.0..1.0`. Range and weight validation fail explicitly; clipping
is used only for negligible floating-point boundary noise. Each opportunity retains
all feature values and a typed numeric component containing feature value, weight,
and contribution. It also carries deterministic factual labels such as kickoff
band, official prediction availability, multiple published signals, configured
competition priority, and required canonical data completeness.

These weights are product heuristics. They are neither ML model probabilities nor
football prediction confidence. FC-010 may later calibrate them against engagement
data. The feature and component structure deliberately allows future comparison with
views, watch time, completion rate, CTR, and installs without implementing analytics
in FC-002.

### Ranking, keys, and bulk reads

Opportunities sort by score descending, kickoff ascending, canonical Match ID
ascending, then stable content-type order (`match_preview`,
`prediction_of_day`). Duplicate `(match_id, content_type)` pairs are removed before
1-based ranks are assigned. A positive caller-supplied `limit` is applied only after
that deterministic ordering; no global top-N exists.

FC-002 previews future content keys without creating content:

```text
match-preview:<canonical-match-id>:<UTC-YYYYMMDD>
prediction-of-day:<canonical-match-id>:<prediction-snapshot-id>
```

Prediction-backed opportunities retain `prediction_snapshot_id` so FC-003 can pin
the exact evaluated provenance. The opportunity remains ephemeral: FC-003 must
revalidate that snapshot and the current publication before creating durable content
because `PredictionPublication` may change after selection.

The selector reads candidates in one bounded canonical Match query with home team,
away team, tournament, and season loaded together. A bulk official selector reads
all matching `PredictionPublication` rows and their snapshots in one further query;
it does not call the single-match selector in a loop. Pure feature and score logic
performs no ORM reads.

FC-002 has no popularity or engagement dataset. Competition priority therefore has
a neutral configurable mechanism rather than fabricated league rankings. Future FC
work may add real team popularity, competition popularity, historical engagement,
and content-outcome features when those governed datasets exist.

## Deterministic structured generation

FC-003 adds the canonical factual script and payload layer under
`content_engine.generation`:

```text
Ranked ephemeral ContentOpportunity
        ↓ revalidate canonical match and persisted prediction provenance
Deterministic Structured Generator (fc003.v1)
        ↓
READY ContentItem (content.v1, exact source snapshot pinned)
        ↓
Canonical Team → TeamCrestAsset → Render Asset Resolution
        ↓
Magicscore Vertical Renderer (fc005c.v1)
        ↓
ContentRender + validated MP4 artifact
        ↓
future publication
```

The service entry point is
`generate_content_from_opportunity(opportunity, now=<aware datetime>)`. The caller
must supply the evaluation time; the generator never reads the current clock and
uses no randomness. A successful call returns a typed result whose disposition is
`created` or `existing`. Unsupported content type, stale opportunity, unavailable
prediction, invalid opportunity provenance, and existing-key provenance conflict
are separate controlled failures rather than generic persistence errors.

### Opportunity revalidation and snapshot pinning

An FC-002 opportunity is a ranking-time observation, not durable authority. Inside
one atomic creation transaction, FC-003 reloads and locks its persisted source rows
and verifies that:

- the canonical match still exists and retains the opportunity kickoff;
- its kickoff remains in the future relative to the explicit `now`, its normalized
  status remains scheduled, and its required canonical relationships remain present;
- any referenced snapshot exists, belongs to that match, has a timezone-aware data
  cutoff strictly before kickoff, and has a valid supported public markets payload;
- Prediction of the Day has a snapshot and the current `PredictionPublication`
  still points to that exact opportunity snapshot.

A changed or removed official selection invalidates Prediction of the Day; the
generator never silently switches to the replacement. Match Preview may omit a
prediction. If its opportunity does contain a valid snapshot, the preview uses and
pins that exact snapshot. It does not discover a different prediction at generation
time. `ApiFootballPredictionSnapshot`, betting records, and on-demand inference are
never substitutes.

### `content.v1` structured payload

FC-007A does not reinterpret the established fields below. It adds only
backward-compatible optional `stat_battle` and `post_match_review` namespaces,
required for their corresponding formats. Historical payloads are not migrated and
remain renderable.

FC-003 defines the previously reserved `content.v1` payload meaning. Its stable
top-level fields are:

```text
version
content_type
generator { name, version }
match { id, home_team, away_team, tournament, country_code, kickoff_at }
prediction { snapshot_id, signals[] }  # omitted when no prediction is used
narrative { hook, sections[] }
cta { text }
```

Kickoff is serialized as an ISO-8601 UTC value ending in `Z`. Match identity is the
canonical `Match.id`; no provider, fixture, raw-data, odds, or bookmaker identifier
is stored. Each signal contains a public market namespace, display-ready label, the
original stored decimal probability, and its deterministic within-group separation.
Team context is included only for team-total signals. The generator identity is
`deterministic_template` version `fc003.v1`. Any later semantic payload change must
use a new payload version rather than reinterpret `content.v1`.

### Signal selection

The generator validates `markets.v1` through the prediction-owned validator and
creates exactly one candidate—the largest published outcome—from each available
probability group. Ties inside a group use fixed schema order. It does not invent a
missing namespace, complementary probability, or normalized value.

Candidates rank by largest-versus-second-largest separation descending, selected
published probability descending, then a readability tie-break order of match
result, both teams to score, total goals, and team totals. Label then provides the
final stable tie-break. Separation is a deterministic distinctiveness measure, not
confidence. Prediction of the Day uses the first signal as primary and at most two
supporting signals. Supporting selection first chooses different market namespaces;
only if fewer than two alternatives exist may it reuse a namespace.

### Templates, language safety, and factual boundary

FC-003 initially supports only Match Preview and Prediction of the Day. Plain Python
functions produce deterministic English title, hook, context, primary signal,
supporting signals, and the separate CTA:

```text
See the full match analysis in Magicscore.
```

Displayed probabilities use whole percentages with deterministic half-up rounding;
the payload retains the exact persisted decimal. Script text is composed from whole
template sentences and must be between 80 and 600 characters. It is never silently
truncated. Templates use probability language and do not claim confidence,
certainty, a guaranteed outcome, or betting advice. Calendar wording is derived in
UTC, avoiding server-local phrases such as “tonight.”

The factual input boundary is limited to canonical Match, Team, and Tournament
fields plus the exact persisted PredictionSnapshot markets. FC-003 does not read raw
provider responses, form, standings, injuries, head-to-head data, odds, web facts,
or prediction execution components.

### Idempotency and downstream boundary

FC-003 uses the FC-002 previewed content key and checks for an existing row before
creation. An existing row is returned only when match, exact snapshot, content type,
payload version, language, and all deterministic generated fields are equivalent.
Different source identity or content under the same key raises a provenance
conflict; historical identity is never mutated. The unique-key race is handled
inside the atomic workflow and resolved through the same equivalence check.

Generated content is marked `ready` because `content.v1` is complete and safe for the
FC-004 renderer to consume without an additional text-generation step. FC-003 never
creates a ContentRender or PublicationJob. It calls no LLM, template engine, TTS,
FFmpeg, social API, football provider, or prediction model.

FC-003 deliberately establishes a guardrail for any later optional rewriting:

```text
canonical data
        ↓
deterministic structured content
        ↓
optional future LLM rewrite
        ↓
renderer
```

Any future rewriting layer must consume the structured factual content; it must not
query football providers or prediction execution paths directly.

## ContentItem lifecycle

`ContentItem` represents a planned or generated content artifact, not an MP4 or
other binary. Its initial content types are match preview, prediction of the day,
post-match recap, stat battle, daily top matches, and data story.

The lifecycle is:

```text
draft → ready → rendering → rendered → approved → queued → published
  └──────────────────────→ failed
published or inactive content → archived
```

FC-001 persists explicit states but intentionally does not implement a general state
machine. Later orchestration tasks may narrow valid transitions without redefining
the stored machine values.

`language` defaults to `en` for the initial English-language international audience.
Additional languages can be added later without introducing translation services or
a locale subsystem in FC-001.

`title`, `hook`, and `script_text` may be blank for drafts. `structured_payload` is a
JSON object for content-specific structured state. Arrays, scalar values, booleans,
and null are rejected. Its explicit version is `content.v1`; future payload schemas
must receive new versions rather than silently changing existing semantics. FC-001
does not define the detailed match-preview schema.

## ContentRender lifecycle

Each `ContentRender` is an independent attempt or output linked to one content item
with `PROTECT`. Multiple attempts preserve renderer history:

```text
ContentItem
  ├── ContentRender v1
  ├── ContentRender v2
  └── ContentRender v3
```

The initial render type is `vertical_video`. Attempt states are queued, rendering,
succeeded, failed, and cancelled; they are independent of `ContentItem.status`.
Width, height, FPS, duration, renderer identity, timestamps, errors, relative artifact
path, and SHA-256 are metadata only. FC-001 does not require a file and does not
calculate hashes. Absolute paths, parent traversal, binary media, and base64 content
are not stored. Future renderers should write a relative logical value such as
`renders/2026/09/abc123.mp4` only after producing an artifact.

## PublicationJob lifecycle

Each `PublicationJob` is one idempotent publication intent or attempt for one
successful `ContentRender`, linked with `PROTECT`. Its caller supplies a unique
`publication_key`; an external post ID is outcome metadata, not internal identity.

Initial platforms are YouTube Shorts, Instagram Reels, TikTok, and Facebook Reels.
States are draft, queued, publishing, published, failed, and cancelled. Attempt count
is nonnegative, and `published_at` is accepted only for the published state (and is
required by it). External URL and post ID can remain blank before publication.

These rows never store API keys, OAuth access or refresh tokens, passwords, client
secrets, or provider credentials. Future adapters must obtain credentials from
environment/configuration and must keep secret material out of persistence and logs.

## Vertical renderer and future publisher boundary

FC-004 implements the first renderer on top of FC-001 persistence. FC-005 evolves
that same content-only boundary into a deterministic motion renderer. It accepts only a
`READY` `content.v1` item and transforms that stored content into an immutable scene
timeline, locally generated Pillow frames, and a silent vertical MP4 through a
controlled FFmpeg boundary:

```text
READY ContentItem
        ↓
Immutable Timeline
        ↓
Motion Choreography
        ↓
Vertical Renderer
        ↓
ContentRender
        ↓
validated MP4 Artifact
        ↓
future publication
```

The FC-005 choreography derives typed motion state from absolute integer frame time;
it does not change the immutable scenes or any content decision. The renderer never
queries football or prediction models to reconstruct content.
Every attempt is persisted and retains its renderer identity and outcome. Only an
ffprobe-validated artifact with a streaming SHA-256 digest succeeds; that success
moves the item to `rendered`. Failure leaves the item safely rerenderable. See
[Content Rendering](CONTENT_RENDERING.md) for the detailed contract.

A future publication worker may select queued jobs and delegate to a platform
adapter. Adapters must not reach backward into provider collection or prediction
execution, and platform-specific protocol details must remain outside the durable
content models.

There is no task queue, scheduler, retry worker, audio generation, TTS, LLM client,
OAuth setup, browser automation, or social API in FC-004/FC-005. Rendering is an explicit
synchronous application service; orchestration remains future work.

## Directional FC roadmap

1. FC-001 Content Engine Foundation
2. FC-002 Content Opportunity Selector
3. FC-003 Structured Script Generator
4. FC-004 Vertical Video Renderer
5. FC-005 Magicscore Motion Design System
6. FC-006 Voiceover + Captions
7. FC-007 Render Pipeline
8. FC-008 Publication Queue
9. FC-009 Social Platform Adapters
10. FC-010 Content Analytics Feedback Loop

This sequence is directional, not an immutable contract. Each task must preserve the
canonical-football, official-prediction, provenance, secret, and external-service
boundaries above.
