# Round in 60 Readiness

## Status

FC-007B.3D implements the deterministic `ROUND_IN_60` content format on top of
`football.services.round_facts.RoundFactsService`. It uses canonical persisted
football facts, ordered multi-match provenance, and the shared content rendering
and audio pipeline.

The format is eligible only when all of the following hold:

- the canonical `Tournament.id` is present in the explicitly reviewed
  `ROUND_IN_60_TOURNAMENT_ALLOWLIST` setting;
- canonical `Tournament` and `Season` identities are saved and consistent;
- `round_number` is a positive integer;
- `RoundFactsService` loads the persisted canonical round successfully;
- the persisted round is closed and data-quality valid; and
- at least one valid ordinary finished result is available.

There is no external schedule-completeness claim. `persisted_member_count` means
only the canonical members returned by the bounded round query. The format does not
infer an `expected_member_count`, a ten-match league size, or the provider's complete
schedule.

The allowlist defaults to empty and therefore fails closed. It contains canonical
database Tournament primary keys only—never provider IDs. Tournament name, slug,
country code, provider JSON, round number, and observed match count cannot make a
tournament eligible. This is an operational V1 safety boundary, not canonical
competition classification. Future canonical competition-type and stage modeling
may replace it.

## Authoritative factual boundary

Round in 60 does not classify matches or calculate round aggregates in
`content_engine`. Selection invokes `RoundFactsService`, and generation re-runs that
service transactionally to reject stale selections. Payload values mirror the
returned immutable `RoundFacts` and `ResultMatchFact` objects.

Generation re-enters the same selector, so removal of a tournament from the
allowlist after selection is treated as a stale/ineligible opportunity.

The football-domain service loads at most 41 rows in one query: 40 supported members
plus a sentinel used to fail a pathological round closed. It selects the home team,
away team, tournament, and season and orders by kickoff then canonical Match ID,
avoiding relationship N+1 queries.

## Closure and result policy

The persisted round is closed only when every member is terminal. Valid finished
results require normalized `finished` status and both scores. Postponed, cancelled,
abandoned, awarded, and walkover members are terminal but do not become ordinary
result cards. Scheduled, live, suspended, interrupted, unknown, otherwise
nonterminal, and finished-with-missing-score members block closure.

Therefore, a persisted set with nine valid results and one postponed member is
eligible and may say **“9 results, 1 postponed.”** It must not say “all 10 scheduled
games” or “9 of 10 scheduled games.”

## Payload and ordering

The content key is:

```text
round-in-60:t<tournament-id>:s<season-id>:r<round-number>:v1
```

The payload records canonical tournament and season identity, round number,
persisted and result counts, terminal non-result counts, aggregate result facts,
every ordered result, and the factual highlight references returned by the service.
Result order is kickoff ascending, then canonical Match ID ascending.

Every displayed result Match is attached through `ContentMatchProvenance` in that
same order. V1 attaches no `PredictionSnapshot` provenance.

## Factual highlights

All aggregates and highlights use valid ordinary finished results only:

- total goals and home/away/draw counts;
- clean-sheet wins, excluding 0–0;
- highest-scoring match;
- biggest winning margin, or null when every result is a draw;
- highest-scoring draw when one exists; and
- most goals by one team in a match.

Ties retain the football-domain service's deterministic ordering: the applicable
primary metric descending, then its specified secondary metric, then kickoff
ascending and canonical Match ID ascending.

## Data quality

The service returns immutable issue codes for canonical data-quality failures,
including duplicate team appearances, missing finished scores, unknown statuses,
and invalid team assignment. Round facts remain auditable, but content eligibility
requires `data_quality_valid=True`. Matches are not deduplicated or silently
discarded.

## Presentation readiness

The sixth and final planned video identity is `round_recap`, a sports-broadcast
scoreboard package with a midnight-charcoal, broadcast-green, white, amber, and
restrained-red palette. Its `scoreboard_roll` scene plan shows all valid results in
deterministic pages of no more than five rows, aggregate facts, the biggest-margin
highlight when present, the highest-scoring match, a terminal-status summary, and
the shared CTA.

Narration uses concise deterministic templates and does not speak every scoreboard
row. The production voice architecture remains Chatterbox profile A / neutral
analyst on CUDA at tempo 0.88. The FC-007B.3D artifact uses FakeTTS and is explicitly
non-production.

Production music uses the `round-in-60-stock-v1` slot. A human must acquire,
license-review, register, and approve a local sports-broadcast recap track at
`artifacts/content/music/stock/round-in-60-track.mp3`, approximately 95–110 BPM,
confident and slightly dramatic but not an epic trailer. Production rendering fails
closed until its complete stock-music manifest entry and file pass validation.

## Explicit exclusions

V1 contains no standings, league points, position movement, title or relegation
implications, PredictionSnapshot, upset calculation, provider call, or LLM-generated
claim. It neither reads provider JSON nor reconstructs RoundFacts inside
`content_engine`.

After production completion of Round in 60, no additional new video formats are
currently planned. The next development phase is the Magicscore Graphic Content
Engine.
