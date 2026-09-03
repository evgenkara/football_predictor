# Magicscore Content Formats

## Purpose and boundary

FC-007A makes format identity explicit while retaining one downstream content,
rendering, and audio stack:

```text
canonical Match / persisted PredictionSnapshot
                    ↓
          ContentOpportunity
                    ↓
       deterministic format builder
                    ↓
             content.v1
                    ↓
            Format Registry
          ┌─────────┼─────────┐
 payload validator  scenes  narration
          └─────────┼─────────┘
                    ↓
 shared motion renderer → shared TTS/captions/audio → MP4
```

`content_engine.formats` registers one immutable `ContentFormatDefinition` for
each supported canonical `ContentItem.content_type`. A definition identifies its
lifecycle, format payload validator, semantic scene-plan builder, narration-plan
builder, and required crest capability. Duplicate registration and unknown formats
fail explicitly. Low-level format definitions perform no Django queries.

Shared infrastructure continues to own `ContentItem`/`ContentRender` persistence,
approved crest resolution, motion state, frame composition, FFmpeg, TTS backends,
ASS captions, exact audio assembly, hashing, and manifests. Formats own eligibility,
factual namespaces, scene order, narration selection, and validation.

FC-007A.1 maps each canonical format to one immutable
`FormatPresentationProfile` containing a visual theme, bounded motion profile, and
approved-stock music selection policy. The mapping changes presentation only; format eligibility,
facts, calculations, settlement, and narration remain owned by the existing format
definitions. See [Content Presentation](CONTENT_PRESENTATION.md).

## Content contract

Historical `content.v1` semantics are unchanged. Prediction of the Day and Match
Preview retain the established top-level `match`, optional `prediction`, `narrative`,
and `cta` fields. FC-007A adds only optional format-owned namespaces:

- `stat_battle` for the exact history policy, source results, sample sizes, and fixed
  recent-form metrics;
- `post_match_review` for the persisted final score, deterministically pre-selected
  review signals, pre-match probabilities, and settlement outcomes.
- `round_in_60` for one closed canonical round, result-only aggregate facts, and
  ordered finished-result cards supplied by `RoundFactsService`.

The namespaces are required only for their corresponding formats. No old JSON is
rewritten, no JSON migration is performed, and historical Prediction-of-the-Day
`content.v1` remains renderable. Validators reject missing facts, invalid IDs/types,
non-finite values, invalid probabilities/sample sizes, future Stat Battle sources,
and unpinned Post-match Review provenance.

## Supported formats

### Prediction of the Day (`prediction_of_day`)

This is the FC-005C/FC-006B regression control. It requires a future scheduled
canonical match and the current official internal pre-kickoff snapshot. Existing
signal selection, deterministic content key, scene hierarchy, 20.4-second standard
three-signal profile, narration, probability semantics, CTA, and captions are
preserved.

### Match Preview (`match_preview`)

Match Preview requires a future scheduled canonical match with complete teams,
tournament, and kickoff. An official internal prediction is optional. If the
selection-time opportunity pins one, one restrained signal is displayed; otherwise
the fixture/context format remains valid. It never performs provider fallback or
render-time inference.

The scene plan is Brand → Matchup → Match Context → optional Model Signal → CTA.
The no-signal profile is 15.0 seconds; the signal profile is 18.8 seconds. Rendering
still requires both approved canonical team crests.

### Stat Battle (`stat_battle`)

Stat Battle is a descriptive pre-match comparison, not a prediction. Its key is:

```text
stat-battle:<canonical-match-id>:last5:v1
```

V1 uses overall last-five form for each team, regardless of home/away venue. Only
canonical matches with `start_timestamp < target kickoff`, finished normalized
status, and persisted scores are eligible. The target, future, unfinished, and
scoreless matches are excluded. At least three qualifying matches per team are
required; otherwise the format is ineligible.

The fixed metrics are points per match, goals scored per match, goals conceded per
match, and win rate. Values derive from exact persisted scores and use deterministic
half-up one-decimal rounding. The payload records each contributing canonical match,
kickoff, goals for/against, and points so leakage validation remains auditable.
Selection for multiple targets uses one bounded history query rather than per-team
or per-stat queries.

Scenes use side-by-side descriptive bars with Magicscore side colors and untouched
crests. Bars are scaled only against the two displayed values; they are not
probability bars and do not imply a winner. Goals conceded is explicitly marked as
a lower-is-better metric in typed scene data.

### Post-match Review (`post_match_recap`)

The repository's canonical stored choice is `post_match_recap`; FC-007A presents it
as “Post-match Review.” Eligibility requires a finished canonical match, persisted
final scores, current official `PredictionPublication`, and an exact
`PredictionSnapshot` whose generation and data cutoff both precede kickoff. The
`ContentItem` pins that snapshot directly. No current or replacement prediction is
looked up during rendering.

The key is:

```text
post-match-review:<canonical-match-id>:<prediction-snapshot-id>
```

V1 settles:

- 1X2 from final home/away scores;
- BTTS Yes when both scores are positive, otherwise No;
- Over/Under on canonical half-goal total lines.

Integer Asian totals, handicaps, and ambiguous team-total settlement are excluded.
Vocabulary is consistently `CORRECT` / `INCORRECT`.

### No-cherry-picking contract

Reviewed signals are chosen before settlement by the same separation, probability,
readability, and market-diversity ordering used by deterministic pre-match content,
restricted to the supported settlement markets. Actual scores are not an input to
signal selection. Only after that immutable ordering is fixed are outcomes settled.
Changing the final result while holding the snapshot fixed therefore keeps signal
identity and pre-match probabilities unchanged; only `correct`/`incorrect` changes.
Incorrect signals are displayed and narrated without softened language.

## Opportunity ranking

Eligibility and scores are deterministic. Because format scores express different
editorial purposes, mixed selections rank independently within each requested
format and return in stable format order. FC-007A does not claim that a Stat Battle
score is numerically comparable with a Prediction-of-the-Day score.

## Weekend Radar (`weekend_radar`)

Weekend Radar is the first canonical multi-match format. Its idempotent key is
`weekend-radar:<local-Friday-date>:v1`. The configured presentation timezone is
`Europe/Kyiv`; selection converts the local Friday 12:00 through Monday 00:00
half-open boundary to UTC before querying canonical kickoff timestamps. This is
equivalent to Friday 12:00 through Sunday 23:59:59.999… locally.

The format selects three to five future, scheduled, complete canonical fixtures
with approved renderable crests. Fewer than three is ineligible. It uses no
provider calls and predictions are optional. The explainable V1 score is:

- configured canonical-tournament priority: 30%;
- closeness of persisted 1X2 probabilities: 15%;
- persisted BTTS Yes / Over 2.5 goal interest: 20%;
- mean persisted prediction-group separation: 10%;
- valid official prediction availability: 10%; and
- canonical data completeness: 15%.

The neutral minimum score is `0.30`, which keeps a complete fixture without a
prediction eligible. Snapshot contributions require the official persisted
snapshot's `created_at`, `generated_at`, and `data_cutoff_at` all to precede
kickoff. Team identity is unique across the collection. The greedy diversity pass
limits a tournament to two fixtures while alternatives at or above `0.30` can
fill the target; it relaxes only that tournament cap when otherwise unable to
form the collection. Sorting is score descending, kickoff ascending, then
canonical Match ID.

The payload stores rank `1..n` in descending editorial quality. Relational
`ContentMatchProvenance.position 0` is rank #1. The shared scene builder reverses
that list only for the visible #5 → #1 countdown. Each card may show one pinned
signal, but narration mentions it only for ranks #1–#3.

### Round in 60 (`round_in_60`)

Round in 60 is a factual completed-round recap. Its canonical key is
`round-in-60:t<tournament-id>:s<season-id>:r<round-number>:v1`. Eligibility comes
from an explicit reviewed canonical Tournament-ID allowlist plus
`football.services.round_facts.RoundFactsService`: facts must be closed,
data-quality valid, and contain at least one valid finished result. The allowlist
defaults empty and uses only canonical primary keys. Names, slugs, country codes,
provider IDs/JSON, round labels, and observed round sizes are not eligibility
signals.

The allowlist is an operational V1 guard, not canonical competition-type or stage
classification. A future canonical competition model may replace it. Generation
revalidates the allowlist through the normal selector before persisting content.

The payload mirrors the service's persisted-member counts, result aggregates,
ordered result facts, and deterministic highlights. Every result Match is attached
through ordered `ContentMatchProvenance`; no PredictionSnapshot is attached. A
postponed, cancelled, abandoned, awarded, or walkover member remains in the
persisted count but is terminal non-result content. No expected schedule size is
inferred.

The scoreboard shows every result in kickoff/Match-ID order, paged at five readable
rows. Deterministic narration covers aggregate facts and at most the biggest-margin
and highest-scoring highlights rather than reading every score. The format contains
no standings, prediction, upset, provider, or external editorial claims.

## Multi-match boundary

FC-007B.1 now provides `ContentMatchProvenance` as the shared relational foundation
for future multi-match formats. It records each canonical Match once per ContentItem
in explicit zero-based order and may pin the exact immutable PredictionSnapshot used
for that match. The atomic service validates the whole typed input collection before
writing; the deterministic query helper preloads match facts and snapshots. Source
rows cannot be replaced, reordered, or deleted after rendering begins or a render
attempt exists.

Weekend Radar and Round in 60 use this boundary. Existing single-match formats
continue to use `primary_match` and `prediction_snapshot`; no historical content is
rewritten. See [Multi-Match Content Provenance](CONTENT_MULTI_MATCH.md).
