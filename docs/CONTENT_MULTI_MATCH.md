# Magicscore Multi-Match Content Provenance

## Purpose and authority

Future editorial formats need several canonical matches in a meaningful sequence.
`primary_match` cannot represent that complete source set, and JSON match IDs alone
would not provide relational integrity or pinned historical prediction identity.
FC-007B.1 therefore adds one downstream content-owned relation:

```text
ContentItem
  ├── ContentMatchProvenance position 0
  │       ├── canonical football.Match
  │       └── optional exact predictions.PredictionSnapshot
  ├── ContentMatchProvenance position 1
  └── ContentMatchProvenance position n
```

The relation is authoritative for the Match and PredictionSnapshot identities used
by multi-match content. Presentation JSON may repeat facts for rendering, but it
must not replace these relational links. Provider fixture IDs and provider
prediction records are never provenance.

## Ordering and snapshot pinning

Callers pass an ordered iterable of immutable `MatchProvenanceInput` values to
`attach_match_provenance`. The service assigns contiguous zero-based positions.
Database constraints require `position >= 0`, make `(content_item, position)`
unique, and make `(content_item, match)` unique. Database insertion order is never
used.

Snapshots are optional because descriptive and post-match collections may not use a
prediction. When supplied, a snapshot must be persisted and belong to the same
canonical Match. The direct foreign key pins that immutable row; future builders and
renderers must not look up a newer `PredictionPublication` selection in its place.

Not every multi-match format is pre-match. Snapshot persistence before kickoff is
therefore opt-in through `require_pre_kickoff_snapshot=True`, which enforces
`PredictionSnapshot.created_at < Match.start_timestamp` for every supplied snapshot.
Prediction-oriented format builders can enable it without imposing that rule on
future post-match analysis.

## Atomic writes and deterministic reads

`attach_match_provenance` materializes and validates the complete typed input,
reloads persisted canonical rows, locks the ContentItem, and changes the ordered
collection inside `transaction.atomic`. A duplicate Match, stale row, wrong input
type, snapshot/Match mismatch, or temporal failure leaves the prior collection
unchanged. Reattaching an identical collection is a no-op.

Editable provenance can be removed through `clear_match_provenance`.
`ordered_match_provenance` always orders by explicit position and uses
`select_related` for the Match, its main canonical relationships, and the optional
PredictionSnapshot, avoiding per-entry provenance queries.

## Lifecycle immutability

The foundation reuses the existing single-match provenance boundary. A draft or
ready ContentItem with no render attempt may receive or revise its ordered sources.
Once the stored item is rendering, rendered, approved, queued, published, or
archived—or once any ContentRender exists—the supported boundary prevents adding,
replacing, reordering, and deleting provenance. Model validation also rejects
ordinary row mutation or deletion across that boundary. Raw SQL and bulk ORM writes
are not supported content workflows.

## Weekend Radar ordering and consistency

FC-007B.2 uses this relation for every Weekend Radar source. The selection tuple,
payload list, and provenance rows are rank #1 first: `position 0 = rank #1`,
`position 1 = rank #2`, and so on. The renderer reverses only the scene traversal
to show the editorial countdown from the lowest selected rank to #1.

Generation attaches the complete collection atomically with
`require_pre_kickoff_snapshot=True`. A payload match repeats the canonical Match
ID and optional exact snapshot ID for presentation, but the relation remains
authoritative. Render validation rejects count, order, Match, team, snapshot, or
pre-kickoff identity mismatches before crest resolution or frame production.

Weekend selection uses the explicit `Europe/Kyiv` content presentation policy:
Friday at 12:00 local through Monday at 00:00 local, converted to a half-open UTC
query window. It returns three to five matches and never pads an ineligible set.

## Backward compatibility and future use

`ContentItem.primary_match` and `ContentItem.prediction_snapshot` are unchanged.
Prediction of the Day, Match Preview, Stat Battle, and Post-match Review continue to
use them, and historical ContentItems are not backfilled.

The new relation is sufficient provenance for later format-specific work:

- Weekend Radar orders future matches and optionally pins their exact snapshots.
- Top Predictions can order matches while pinning every exact selected snapshot and
  enabling the pre-kickoff rule.
- Round in 60 can order completed matches with optional prediction provenance.
- League Pulse can identify its ordered relevant canonical matches and pin snapshots
  only where predictions are actually used.

The remaining formats, their payloads, generation rules, rendering, narration, and
music remain outside FC-007B.1/FC-007B.2.
