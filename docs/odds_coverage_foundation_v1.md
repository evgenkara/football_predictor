# Magicscore Odds Coverage Foundation v1

## Boundary and architecture

Models consume `OddsContext`; they do not consume API-Football payloads,
Altenar IDs, OddsPapi market IDs, or provider-specific fixture IDs.

```text
provider receipt -> provider normalizer -> safe fixture identity
  -> CanonicalQuote -> cutoff resolver -> no-vig market
  -> source router -> OddsContext -> future model integration
```

The implementation is additive under
`predictions/services/odds_foundation/`. The domain, normalization, snapshot,
routing, context and coverage modules are pure Python. Django is imported only
by `repository.py` and the management command. No current production prediction,
Official Pick, Telegram, or Arena selection path imports this package.

No schema change is introduced by this tranche. API-Football already retains
complete immutable raw snapshots. BETON retains immutable filesystem receipts.
An existing uncommitted OddsPapi shadow experiment also has canonical rows, but
its schema is receipt-specific. Making that table the universal contract would
incorrectly bind all future sources to an OddsPapi foreign key. The v1 service
contract can consume it when its table exists without requiring it.

## Canonical markets

| Market ID | Selections | Line |
|---|---|---|
| `MATCH_WINNER_1X2` | `HOME`, `DRAW`, `AWAY` | null |
| `TOTAL_GOALS_15` | `OVER`, `UNDER` | exactly 1.5 |
| `TOTAL_GOALS_25` | `OVER`, `UNDER` | exactly 2.5 |
| `TOTAL_GOALS_35` | `OVER`, `UNDER` | exactly 3.5 |
| `BTTS` | `YES`, `NO` | null |
| `DOUBLE_CHANCE` | `HOME_DRAW`, `DRAW_AWAY`, `HOME_AWAY` | null |
| `ASIAN_HANDICAP` | `HOME`, `AWAY` | HOME handicap |

Asian handicap uses one paired-book line: the signed HOME handicap. An AWAY
provider selection is converted to the corresponding HOME line, while its side
remains `AWAY`. Provider IDs are retained only as provenance.

`CanonicalQuote` retains fixture and market semantics, decimal odds, raw implied
probability, optional no-vig probability, provider/bookmaker, capture and kickoff
times, quote status, provider event/market/selection IDs, identity evidence, and
raw provenance. `bookmaker`, provider-native IDs, and identity confidence may be
null when the receipt genuinely lacks them. Semantic market, selection, odds,
provider, capture time and kickoff are never null.

## No-vig rules

For a complete mutually exclusive book:

```text
q_i = 1 / decimal_odds_i
p_i = q_i / sum(q)
overround = sum(q)
```

Odds must be finite and greater than 1.0. Every required selection must occur
exactly once, active selections must form the complete book, probabilities must
be finite, and the normalized sum must be within `1e-9` of one. Incomplete books
retain raw implied probability but never receive a canonical no-vig probability.
Double Chance is complete at three selections but is not mutually exclusive, so
v1 deliberately does not invent a no-vig distribution for it.

## Snapshot and cutoff semantics

Cutoffs are `T24`, `T12`, `T6`, `T3`, `T1`, and `CLOSE`. Target cutoffs are
strictly as-of queries. For example, T6 can use T6:05 but cannot look ahead to a
quote captured at T5:55. `CLOSE` is the latest capture strictly before kickoff;
post-kickoff rows are invalid.

The nearest eligible snapshot is deterministic. Equal candidates are ordered by
latest capture, provider and bookmaker. A complete snapshot is `EXACT_OR_GOOD`
inside these default tolerances:

| Cutoff | Good tolerance (older than target) |
|---|---:|
| T24 | 6h |
| T12 | 3h |
| T6 | 2h |
| T3 | 1h |
| T1 | 30m |
| CLOSE | 1h before kickoff |

The immutable `CutoffPolicy` makes tolerances configurable. Older selections are
returned as `STALE`, never silently relabeled. Other statuses are `PARTIAL`,
`MISSING`, `AMBIGUOUS_IDENTITY`, and `INVALID`. Resolution metadata includes the
requested cutoff, selected capture time, actual seconds to kickoff, age from the
target, provider, completeness and reason.

## Routing

The router ranks safe candidates by identity confidence, complete selection set,
resolution/validity status, freshness, then configured provider preference. The
default preference is API-Football, BETON/Altenar, then OddsPapi, but preference
is only a final tie-breaker; no provider always wins. Metadata exposes chosen and
alternate providers, the ranking reason, and whether a configured fallback was
used. Route decisions log structured DEBUG fields rather than per-row INFO logs.

## Identity boundary

Persisted canonical foreign keys map to `SAFE` with explicit provenance. BETON
uses `data_collector.beton_altenar.safe_resolution.resolve_safe_fixtures`; the
foundation only adapts its result. It does not introduce another matcher.
Canonical classes are `SAFE`, `REVIEW`, `AMBIGUOUS`, and `UNMATCHED`. Only SAFE
results enter routing; ambiguous candidates are surfaced and never forced.

## OddsContext API

```python
from predictions.services.odds_foundation import Cutoff, MarketId
from predictions.services.odds_foundation.context import get_odds_context

context = get_odds_context(
    fixture_id,
    cutoff=Cutoff.T24,
    required_markets=(MarketId.MATCH_WINNER_1X2, MarketId.BTTS),
)
```

Research can inject `InMemoryOddsRepository` for fully reproducible, database-free
runs. The result contains routed markets, provider coverage, source count,
completeness, quote quality, capture range, missing markets and warnings. Each
market retains odds, implied/no-vig probabilities, timing and provenance.

## Coverage and model contracts

The pure coverage engine reports every v1 market plus:

- `CORE_3`: 1X2 + OU2.5 + BTTS
- `GOAL_MARKETS`: OU1.5 + OU2.5 + OU3.5 + BTTS
- `FULL_V1`: all seven v1 markets

`MODEL_ODDS_REQUIREMENTS` is evidence-based: V091 currently has no market input
and records 1X2 as its optional modernization input; M10 and M7 require 1X2;
current M17 evidence requires 1X2 and OU2.5 with BTTS optional; Goal Distribution
requires 1X2, all three total lines, and BTTS. A purely optional contract counts
as odds-ready only when at least one optional market is present.

Failure reasons are structured as `NO_PROVIDER_EVENT`, `UNMATCHED_FIXTURE`,
`AMBIGUOUS_FIXTURE`, `MISSING_MARKET`, `INCOMPLETE_MARKET`, `STALE_QUOTE`,
`INVALID_ODDS`, `PROVIDER_ERROR`, `UNSUPPORTED_MARKET`, and `NO_SAFE_IDENTITY`.
Failure percentages use fixture-market opportunities as their denominator.

Run the DB-backed board (it never calls a provider):

```bash
python manage.py audit_magicscore_odds_coverage_v1 \
  --date 2026-09-29 --days 1 --cutoff T24 \
  --output artifacts/odds_foundation_v1/current_coverage.json
```

Use `--json` for JSON stdout. The JSON output always contains all six cutoffs;
`--cutoff` selects the primary human-readable board. The command also reads
immutable BETON history from `--beton-history-root` (default
`cache/beton_altenar/history`). A snapshot without a valid frozen API-context
sidecar is reported as `MISSING_LEGACY` and contributes no quotes; the audit
never reconstructs old identities from mutable current database state.

## Adding a provider

1. Retain an immutable raw receipt and its capture time.
2. Normalize provider-native markets to `CanonicalQuote`; do not expand the
   canonical vocabulary with provider IDs.
3. Resolve provider events through an existing safe matcher or emit the canonical
   `IdentityResolution` contract. Never coerce ambiguous identity.
4. Expose quotes behind `OddsRepository` (or materialize rebuildable rows later).
5. Add provider fixtures for suspended selections, malformed odds, line direction,
   provenance and cutoff timing.
6. Add the provider to `RouterConfig`; model code remains unchanged.
