# Architecture

## Static graphic content

GC-001 adds a separate deterministic still-image consumer of persisted Magicscore
content. It supports Prediction of the Day cards as 1080×1350 POST and 1080×1920
STORY PNGs, uses approved local crests, and pins the existing `ContentItem` prediction
provenance. It has no video timeline, FFmpeg, audio, provider, inference, or
publication dependency. See [Graphic Content Engine](GRAPHIC_CONTENT_ARCHITECTURE.md).

The new-video-format phase is feature-frozen. Existing video formats remain
supported. Round in 60 final production audio is deferred and is not an architectural
blocker for graphics.

## Content audiovisual finishing

FC-007A inserts an explicit format registry inside the downstream content boundary:

```text
Content opportunity
   ├─ Prediction of the Day
   ├─ Match Preview
   ├─ Stat Battle
   └─ Post-match Review
             ↓
       Format Registry
             ↓
 shared motion renderer / shared voice and captions
```

The four formats refer to one canonical match and use existing `primary_match` and
prediction-snapshot provenance. Multi-match formats remain deferred until FC-007B
defines ordered, immutable multi-match provenance. See
[Single-Match Content Formats](CONTENT_FORMATS.md).

FC-007A.1 gives those formats four explicit show identities through one immutable
presentation registry and the existing shared renderer/audio stack. Approved local
stock beds are ducked beneath unchanged narration; no schema,
provider, prediction, or client boundary changes. See
[Content Presentation](CONTENT_PRESENTATION.md).

Magicscore content presentation is downstream of the canonical football and
prediction layers. Deterministic `content.v1` first produces a preserved silent
FC-005C motion render. FC-006 then derives local phrase narration and ASS captions,
assembles an exact-duration voice track, and persists a separate audiovisual
render with operational source provenance. It introduces no upstream football or
prediction architecture change and no publication behavior. See
[Content Audio](CONTENT_AUDIO.md) and [Content Rendering](CONTENT_RENDERING.md).

Football Predictor / Magicscore separates provider collection, the canonical
football domain, and prediction workflows. The existing high-level flow and
the intended presentation layers are:

```text
External Providers
        ↓
data_collector
        ↓
RawMatchData / canonical football entities
        ↓
normalization
        ↓
features / prediction services
        ↓
predictions
        ↓
football application/query layer
        ↓
REST API /api/v1/
        ↓
Web / Android
```

The initial Web presentation foundation follows the client boundary explicitly:

```text
Web browser (Django shell + local CSS/JavaScript)
        ↓
REST API /api/v1/
        ↓
football/prediction application layers
```

The `webapp` Django view renders HTML only. It does not query football or
prediction models; browser-side JavaScript consumes the public REST contract.
FP-010 adds the browser-rendered daily Match Center on top of the FP-009 shell.
It collects the selected UTC day's paginated canonical matches through
`/api/v1/matches/`, groups and renders them in the browser, and localizes only
kickoff display. FP-011 replaces the ORM-free match-detail placeholder with an
ORM-free shell that passes only the canonical route ID. Browser JavaScript loads
the canonical match first, then independently loads normalized statistics and
the current officially published prediction through the three existing
`/api/v1/matches/{id}/` resources. The presentation layer performs no provider
collection or prediction execution, and partial or unavailable secondary data
does not conceal canonical match identity.
See [Web Architecture](WEB_ARCHITECTURE.md).

FP-012 adds a second, independent presentation client on the same public API
boundary. FP-013 connects that native Kotlin/Compose client to the canonical
daily Match Center through Retrofit and a repository/ViewModel boundary:

```text
Web browser ───────┐
                   ↓
             REST API /api/v1/
                   ↑
Android app ───────┘
```

```text
Android Match Center
        ↓
Magicscore REST API /api/v1/
        ↓
football application/domain layers
```

Android selects a UTC API calendar day, collects all bounded pagination pages,
maps public DTOs into provider-neutral client models, and groups the result by
the nested canonical tournament summary. Kickoffs render in device-local time.
The list makes no per-match requests. FP-014 follows canonical match-ID
navigation with a native Match Detail flow:

```text
Android Match Detail
        ↓
canonical match first: /matches/{id}/
        ↓
statistics + official prediction concurrently:
/matches/{id}/statistics/ + /matches/{id}/predictions/
        ↓
independent available / unavailable / error sections
```

An unknown primary match stops secondary requests. The detail presentation
preserves nullable statistics, partial prediction markets, and decimal
probabilities until UI-only percentage formatting. It neither calculates
confidence nor performs provider access or inference.

Neither presentation client accesses the football ORM, PostgreSQL, provider
integrations, or prediction engines. See [Android Architecture](ANDROID_ARCHITECTURE.md).

## Application responsibilities

### `football`

The canonical football domain owns teams, tournaments, seasons, matches,
external-provider identity mappings, provider-response audit data such as
`RawMatchData`, normalization, and reusable football feature services.
Canonical relationships and raw-source traceability belong here rather than in
presentation code. `Match.round_number` is the nullable provider-neutral ordinary
round/matchday number; ambiguous stages and unsupported provider labels remain null
and provider-specific round text remains raw data rather than a canonical value.

### `data_collector`

The collection layer owns integrations with external providers and the
pipelines that acquire and store their data. It is responsible for provider
protocols, quotas and pacing, cursor semantics, challenge handling, batch
limits, and timezone-aware collection. Provider responses flow into raw and
canonical storage; collectors do not become presentation endpoints.

### `predictions`

The prediction layer owns prediction workflows, datasets, research,
evaluation, feature consumption, model execution, and auditable prediction or
bet snapshots. Pre-match work must use only information available before
kickoff and must preserve feature and model reproducibility.

## Presentation boundaries

Read-only canonical catalog and match queries live in `football/application/`. This is
the boundary between canonical Django models and presentation code: it owns
deterministic ORM ordering and relationship loading, while API views own HTTP,
pagination, and serialization. The first catalog service exposes teams,
tournaments, and seasons without writes, provider calls, or collection side
effects. Season queries load their tournament relationship for the compact
public tournament summary.

The match query service owns deterministic chronological ordering, UTC-day and
canonical relationship filtering, relationship loading, and pure public-status
normalization. It reads canonical `Match` records only and never collects data,
calculates predictions, or changes stored statuses.

Canonical match-statistics presentation follows this flow:

```text
provider-normalized MatchStatistics
        ↓
canonical statistics selection policy
        ↓
Magicscore match statistics API
```

The read-only selection policy lives in `football/application/statistics.py`.
Its current internal priority is API-Football followed by SofaScore. A public
response is always derived from one complete normalized `MatchStatistics` row;
fields from different providers are never merged. Provider selection belongs
in the application layer, while serializers only map the selected row to the
provider-neutral public structure and views only handle HTTP behavior. The API
does not expose the selected provider, its `raw_source`, or raw provider data.

The application layer does not replace the canonical models or introduce a
generic repository abstraction. Provider integration remains in
`data_collector`, and prediction workflows remain in `predictions`.

The versioned REST API lives in the dedicated `api` presentation application.
API views and serializers may validate HTTP input, serialize domain or
application data, and invoke application or domain services. They must not own
collection or prediction logic. Future Web and Android code must use this API,
which builds on the existing domain and prediction services. The API and other
presentation clients must not:

- call SofaScore directly;
- call API-Football directly;
- call OddsPapi directly;
- query PostgreSQL from Android;
- duplicate prediction algorithms in serializers or views;
- rewrite `RawMatchData` for presentation purposes;
- send Telegram messages from API views or serializers; or
- contain Android-specific logic.

`RawMatchData` remains the provider-response audit and source-of-truth layer.
Presentation-specific transformations should be derived downstream without
altering stored provider responses.

The `/api/v1/` foundation exposes deterministic root and process health
endpoints. Its football catalog exposes read-only canonical teams,
tournaments, and seasons through the football application/query layer. The API
also exposes canonical match discovery and detail through the dedicated match
query service, plus the explicitly published Magicscore prediction for a canonical
match. It does not expose users, subscriptions, provider identifiers, provider
predictions, betting decisions, or raw provider data. The health endpoint does not
query databases, caches, or external services.

## Prediction persistence and presentation boundary

FP-007 implements the algorithm-agnostic persistence and selection boundary, and
FP-008 exposes its current official selection through a read-only REST endpoint. No
production-ready Magicscore prediction algorithm has been selected:

```text
prediction algorithms / research components
        ↓
explicitly approved inference (future; no engine selected)
        ↓
validated immutable PredictionSnapshot (canonical Match FK)
        ↓
PredictionPublication
        ↓
prediction application lookup
        ↓
REST prediction endpoint
        ↓
Web / Android
```

`PredictionSnapshot` stores immutable run identity, timing metadata, and a versioned
provider-neutral markets payload. `PredictionPublication` is the separate mutable
one-per-match pointer that selects the current official snapshot. External provider
predictions remain benchmark data, and betting decisions remain a downstream
strategy concern; neither may silently serve as the official forecast. The REST GET
path performs only canonical match lookup, official snapshot selection, and public
serialization; it performs no inference and has no persistence side effects.

See [Prediction Architecture Audit](PREDICTION_ARCHITECTURE_AUDIT.md) and
[Prediction API v1 Design](PREDICTION_API_V1_DESIGN.md) for the FP-006 analysis and
future API design. See [Prediction Persistence](PREDICTION_PERSISTENCE.md) for the
implemented storage and publication contract. FP-008 adds the API endpoint without
selecting or executing an inference engine.

## Content production boundary

FC-001 adds `content_engine` as a separate downstream content-production subsystem:

```text
Canonical Football Data
        │
Official PredictionSnapshot
        │
        ↓
Content Engine
        ↓
Canonical Team → approved local TeamCrestAsset
        ↓
Render Asset Resolution → Vertical Motion Renderer (FC-005B; content.v1 facts)
        ↓
ContentRender + validated MP4 artifact
        ↓
Publication Queue
        ↓
Social Platform Adapters (future; not implemented in FC-001)
```

The Content Engine may read canonical `football.Match` records and the exact
persisted `PredictionSnapshot` selected through the official prediction service. It
stores content provenance, render-attempt metadata, and publication-job metadata. It
does not collect or normalize football data, run prediction inference, render media,
generate text/audio, or contact social platforms. `ContentItem` points directly to
the snapshot actually used so later changes to the current `PredictionPublication`
pointer cannot rewrite historical content provenance.

See [Content Engine Architecture](CONTENT_ARCHITECTURE.md) for the model lifecycles,
service boundary, credential policy, and directional FC roadmap.

FC-002 adds a schema-free, read-only selection step inside that downstream boundary:

```text
Canonical Match + current Official PredictionSnapshot
        ↓
Content Opportunity Selector
        ↓
Ranked ephemeral opportunities
        ↓
Deterministic Structured Generator (FC-003)
        ↓
READY ContentItem with content.v1 payload
        ↓
TeamCrestAsset resolution → Magicscore Vertical Motion Renderer (FC-005B)
        ↓
ContentRender + silent 1080×1920 MP4
        ↓
future publication
```

The selector reads canonical identities and official persisted prediction payloads
only. It performs no prediction execution, provider access, content persistence, or
generation and introduces no external dependency. FC-003 revalidates each selected
opportunity, requires the same current official snapshot for Prediction of the Day,
pins the exact snapshot used, and idempotently generates factual title, hook, short
script, CTA, and renderer-safe structured payload. It uses deterministic Python
templates only and creates no render or publication row. Any future optional LLM
rewrite must sit after this canonical structured layer and before the renderer.

FC-004 is a content-only presentation boundary. It validates the stored `content.v1`
shape, constructs an immutable deterministic timeline, generates local text/graphic
frames, and invokes FFmpeg through an argument-list subprocess with no shell. It
does not import or query football or prediction domains. A render succeeds only
after ffprobe verifies its video stream and a streaming SHA-256 digest is stored.
It creates no publication job, audio, provider request, or inference execution. See
[Content Rendering](CONTENT_RENDERING.md).

FC-005 keeps that boundary and immutable scene timeline, then derives deterministic
motion state from absolute 30 fps frame time. Pillow composes a complete temporary
frame sequence and the controlled FFmpeg boundary encodes an exact-duration silent
MP4 under renderer version `fc005.v1`. Motion never selects or rewrites content and
introduces no upstream dependency.

FC-005B adds mandatory approved canonical team crests, human kickoff presentation,
and brighter procedural football visuals. FC-005C retains those boundaries and
restores a 20,400 ms standard prediction profile under renderer version `fc005c.v1`;
its perceived energy comes from deterministic intra-scene parallax, camera drift,
light/accent effects, tactical motion, ball trajectories, and crest micro-motion.
