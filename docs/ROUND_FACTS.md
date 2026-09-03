# Canonical Round Facts

## Scope

`football.services.round_facts.RoundFactsService` is the provider-neutral factual
boundary for one persisted canonical competition round. It does not call providers,
read provider JSON, calculate standings or predictions, or construct content.

## Identity

The input is one persisted canonical `Tournament`, its persisted canonical `Season`,
and a positive integer `round_number`. Unsaved objects, a season from another
tournament, and null, boolean, zero, negative, or non-integer round values are
rejected before any match query. There are no provider IDs in the contract.

## Query contract and safety bound

The service filters `Match` by all three identity members, eager-loads `home_team`,
`away_team`, `tournament`, and `season`, and orders by `start_timestamp`, then
canonical `Match.id`. It does not filter statuses or scores in SQL because every
persisted member is needed for closure classification.

The queryset reads at most `MAX_ROUND_MEMBERS + 1` rows. V1 sets
`MAX_ROUND_MEMBERS = 40`; observing row 41 raises the controlled
`RoundMemberLimitExceeded` error. This protects callers from pathological accidental
result sets without hard-coding a normal league size.

No rows raises the controlled `EmptyRound` error and is never represented as a
closed round.

## Persisted membership, not schedule completeness

`persisted_member_count` is exactly the number of canonical rows returned for the
identity. `expected_member_count` is always `None` in V1. The service does not infer
how many fixtures a competition round ought to contain, so `closed=True` means all
persisted members are terminal—not that an external schedule is known to be
complete.

## Member classification and closure

Stored statuses pass through
`football.application.matches.normalize_public_status`. The service then emits one
of these typed member states:

- `FINISHED`: normalized `finished` with both canonical scores present;
- `POSTPONED`, `CANCELLED`, `ABANDONED`, `AWARDED`, or `WALKOVER`;
- `PENDING_OR_ACTIVE`: scheduled, live, interrupted, or suspended; or
- `INVALID`: unknown status, or finished with either score missing.

The first six states are terminal. `PENDING_OR_ACTIVE` and `INVALID` are blocking.
The round is closed exactly when every persisted member is terminal. There are no
percentages, deadlines, kickoff-time guesses, or expected-size guesses.

Postponed, cancelled, and abandoned rows remain members and have separate counts,
but never create ordinary result facts. Awarded and walkover rows follow the same
conservative V1 policy even if scores are stored: the current canonical schema does
not prove ordinary final-score semantics for them.

## Result facts

Only valid `FINISHED` members produce immutable `ResultMatchFact` values. Each value
exposes the canonical match, home and away score, total goals, signed home-minus-away
goal difference, `HOME`/`AWAY`/`DRAW` winner, and clean-sheet-win flag. A clean-sheet
win requires a winner and an opponent score of zero; 0-0 is not one.

## Aggregate formulas

All aggregates use valid ordinary result facts only:

- `total_goals`: sum of both scores;
- `home_wins`, `away_wins`, and `draws`: count by score-derived winner;
- `clean_sheet_wins`: wins where the losing score is zero;
- `highest_scoring_match`: maximum combined goals;
- `biggest_winning_margin`: maximum absolute goal difference among wins only;
- `highest_scoring_draw`: maximum combined goals among draws only; and
- `most_goals_by_one_team_match`: maximum single-team score.

Ranked facts are `None` when their candidate set is empty. In particular,
`biggest_winning_margin` is `None` for an all-draw result set.

## Deterministic tie-breaking

- Highest-scoring match: total goals descending, kickoff ascending, Match ID
  ascending.
- Biggest winning margin: absolute goal difference descending, total goals
  descending, kickoff ascending, Match ID ascending.
- Highest-scoring draw: total goals descending, kickoff ascending, Match ID
  ascending.
- Most goals by one team: higher single-team score descending, total goals
  descending, kickoff ascending, Match ID ascending.

The base member and result order is always kickoff ascending, then Match ID
ascending.

## Data quality

Facts remain constructible when round structure is suspicious; matches are never
deduplicated or silently discarded. `data_quality_valid` becomes false and
immutable typed issues identify:

- `DUPLICATE_TEAM` when a team appears in multiple round matches;
- `DUPLICATE_FIXTURE` for the same ordered home/away assignment and kickoff;
- `INVALID_TEAM_ASSIGNMENT` when one team occupies both sides;
- `MISSING_SCORE_FOR_FINISHED`; and
- `UNKNOWN_STATUS`.

Issue ordering and referenced match-ID ordering are deterministic. Required foreign
keys prevent persisting a genuinely missing team relation through the normal model
contract; same-team assignment is the constructible invalid relationship covered by
V1.
