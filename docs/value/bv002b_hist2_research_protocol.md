# BV-002B-HIST2 — frozen historical research protocol

**BV-002B-HIST2 READY FOR CONTROLLED BASELINE EXPERIMENTS.** Evidence date:
September 13, 2026; policy `bv002b-hist2-v1`. This decision permits a subsequent,
separately frozen baseline-model task. No model was fitted, no profitability or
strategy was estimated, no provider was called, and no production or prospective
data was changed. BV-002B2 remains **ACCUMULATING; MODEL EXPERIMENTS NO-GO** for
prospective evidence.

The immutable inputs are HIST1's 80,905 safely matched Football-Data rows and its
166,646-row API-Football identity freeze. The feature prototype uses only verified
completed identity rows whose kickoff is strictly before the target. Normalized
statistics are loaded in bulk from stored API-Football data. Current database
existence does not establish that a target-match fact was knowable before kickoff.

## Cohorts and timing contract

The four purposes are logically separate and must never be pooled as one generic
historical market cohort.

| Cohort | Source timing | Permitted use | Prohibited inference |
|---|---|---|---|
| `HIST_MARKET_CLOSING` | `CLOSING` | Bookmaker calibration, market efficiency/de-vig work, closing outcome baseline | A 6–30h or 12h decision-time claim |
| `HIST_MARKET_EARLY` | `EARLY_COLLECTED` | Earlier-market description and exploratory features | Literal opening price or a known lead time |
| `HIST_MARKET_PRE_CLOSING` | `PRE_CLOSING` | Historical comparison, calibration and paired movement | A precise Magicscore decision timestamp |
| `PROSPECTIVE_MAGICSCORE` | Actual B2 capture | Later true 6–30h prospective validation | Use during HIST development |

All historical `captured_at` and `source_capture_timestamp` values remain null.
`EARLY_COLLECTED` is not literal opening, and closing odds are never substituted
into early experiments. Timing-specific local manifests make this separation
machine-checkable.

Clean bookmaker 1X2 availability is 29,400 early, 30,527 pre-closing and 76,684
closing fixtures. Exact clean-timing combinations among all 80,905 safe matches are:

| Combination | Matches |
|---|---:|
| Early + closing | 29,400 |
| Pre-closing + closing | 26,506 |
| Pre-closing only | 4,021 |
| Closing only | 20,778 |
| No clean bookmaker 1X2 | 200 |
| Early only | 0 |

Thus 29,400 early-to-close and 26,506 pre-close-to-close fixture pairs support
paired market work. Pairing must be by the same bookmaker when measuring movement;
the fixture overlap is only an upper bound on bookmaker-paired observations.

## Feature availability and safety

| Feature family | Classification | Protocol |
|---|---|---|
| Prior results and goals for/against | `SAFE_IF_LAGGED` | Verified completed matches; kickoff strictly before target |
| Prior home/away form and head-to-head | `SAFE_IF_LAGGED` | Same strict lag; H2H is approved but not in the first prototype |
| Prior xG, shots, possession, cards, corners | `SAFE_ONLY_FOR_RECENT_PERIOD` | Lagged normalized rows; expose missingness, never backfill the rolling window |
| Historical player participation | `SAFE_IF_LAGGED` | Earlier completed matches only; not in the first prototype |
| Bookmaker probabilities | `SAFE_IF_LAGGED` | Only the experiment's explicit historical timing class |
| Standings | `UNSAFE_WITH_CURRENT_DATA` | No historical as-of snapshot; current values could include target/future results |
| Target statistics and target xG | `POST_EVENT_ONLY` | Never exposed |
| Target lineups and injuries | `UNKNOWN_AVAILABILITY` | Never exposed without trustworthy publication time |
| Coach/team metadata and competition strength | `UNKNOWN_AVAILABILITY` | No historical as-of semantics established |

The first safe football protocol uses last 3, 5 and 10 completed matches,
season-to-date, and last-five same-venue history for each team. A target at `T`
can use only `prior_match.kickoff < T`. Statistics availability never changes which
matches occupy a window: missing data remains missing rather than pulling older
matches into the window. The prototype derives points, goals for/against and, when
available, two-sided xG, shots, shots on target, possession, corners and cards.

The full identity freeze contains 164,797 trustworthy ordinary completed history
matches. Of 80,905 HIST1 targets, complete two-sided target-row coverage is:

| Family | Targets | Coverage |
|---|---:|---:|
| Goals | 80,905 | 100% (verified HIST1 identity/outcome) |
| Shots | 54,440 | 67.29% |
| Shots on target | 54,851 | 67.80% |
| Possession | 54,445 | 67.29% |
| Corners | 55,041 | 68.03% |
| Cards | 21,810 | 26.96% |
| xG | 11,414 | 14.11% |

Coverage is strongly era-concentrated and all normalized rows used here are from
API-Football. Target xG is absent through 2022 in this matched freeze, then covers
37.79% of 2023 targets, 54.14% in 2024, 60.39% in 2025 and 72.69% in 2026. Other
core target statistics are about 91% in 2023–2026, while cards remain only about
15–19%. League, country, season and calendar-year tables are retained in
`feature_availability_summary.json`. xG is therefore **optional and restricted to
a separate recent-era experiment**, never required for the primary cohort.

API-Football lineup payloads exist for all 80,905 targets and 80,698 are nonempty,
but zero have a publication timestamp established by the stored schema. `fetched_at`
is ingestion time, not publication time. There is no dedicated injury `RawMatchData`
type. Target lineups and injuries are excluded. Earlier-match player participation
may be studied later under strict lagging.

## Candidate universes

Selection is based only on identity, feature availability, market coverage and
chronological support—not outcome performance.

| Universe | Definition | Rows | Train / validation / historical test | Leagues / countries | Date span | Assessment |
|---|---|---:|---:|---:|---|---|
| `UNIVERSE_A` | Clean closing 1X2, five prior verified results per team, frozen split period | **74,875** | 45,861 / 12,118 / 16,896 | 38 / 27 | 2012-04-14–2026-06-27 | Primary; adequate for pooled baselines |
| `UNIVERSE_B` | Universe A, top divisions of England, France, Germany, Italy and Spain | 14,472 | 9,338 / 2,060 / 3,074 | 5 / 5 | 2012-08-10–2026-05-24 | High-quality major-league candidate |
| `UNIVERSE_C` | Recent (since 2018-07-01), Universe A plus ≥3/5 prior matches with shots, SOT, possession, corners and cards for both teams | 3,769 | 3,343 / 299 / 127 | 30 / 26 | 2018-07-01–2026-06-17 | Descriptive/development only; evaluation support is insufficient |

Universe A is the chosen primary universe. Its HOME/DRAW/AWAY counts are
32,825/19,984/22,066 (43.84%/26.69%/29.47%). All 74,875 rows have a timing-compatible
closing probability vector; 28,758 have at least three clean bookmakers. The frozen
consensus remains `proportional-devig-component-median-renormalized-v1`: proportional
de-vig per book, component-wise median, then renormalization. Outcomes never tune it.
One book is mathematically supported and flagged by `bookmaker_count`; calibration
claims requiring a multi-book consensus use the 28,758-row ≥3-book subset.

For Universe A, both teams have at least three available observations within last
five for shots on 52,237 rows, shots on target on 52,601, possession on 52,089,
corners on 52,869, cards on 14,903 and xG on 10,305. These fields remain optional;
all 74,875 rows have the primary lagged results/goals features. Universe B has
14,472 rows and 7,203 with ≥3 books. Universe C has only 329 with ≥3 books and only
62 with ≥3/5 prior xG for both teams.

Sample adequacy is purpose-specific. A and B have adequate pooled chronological
outcome-training and validation counts. Per-league experiments require their own
partition/class checks; the pooled total grants no league-level claim. Universe C's
299 validation and 127 historical-test rows are not adequate for a final rich-feature
evaluation. All timing classes have ample descriptive calibration volume, but only
timing-compatible and sufficiently multi-book subsets may support later calibration.

## Frozen chronological evaluation

Random splits are forbidden. Half-open UTC periods follow practical full-season
boundaries:

| Partition | Period | Universe A rows | HOME / DRAW / AWAY |
|---|---|---:|---:|
| `TRAIN` | 2011-01-01 ≤ kickoff < 2021-07-01 | 45,861 | 20,163 / 12,213 / 13,485 |
| `VALIDATION` | 2021-07-01 ≤ kickoff < 2023-07-01 | 12,118 | 5,265 / 3,288 / 3,565 |
| `HISTORICAL_TEST` | 2023-07-01 ≤ kickoff < 2026-07-01 | 16,896 | 7,397 / 4,483 / 5,016 |

Rows in the incomplete 2026/27 season after June 30 are outside this freeze; 734
otherwise eligible targets are excluded. The periods are ordered and disjoint.
`HISTORICAL_TEST` is a retrospective test with unknown historical ingestion timing;
it is explicitly weaker evidence than a true prospective test.

The post-A5 B2 cohort begins at `2026-09-12T05:52:52.742979Z` and remains untouched.
HIST development must not inspect its outcomes to select features, hyperparameters,
bookmaker baseline, model class or thresholds. Only a later, pre-registered task may
apply a frozen model to `PROSPECTIVE_MAGICSCORE` exact-timestamp data.

## Future experiment families

`MODEL_FOOTBALL_ONLY` uses only the frozen lagged football features and measures
independent predictive information. It must not ingest market probabilities.

`MODEL_MARKET_AUGMENTED` uses the identical football rows plus probabilities from
one explicitly declared, compatible timing class. Its purpose is to test incremental
information beyond market price. Good outcome prediction by such a model is not
independent superiority over bookmakers. A closing experiment evaluates closing;
an early experiment evaluates `EARLY_COLLECTED`; neither is evidence of Magicscore
performance 6–30h before kickoff. That claim requires B2.

## Leakage, exclusions and reproducibility

Stable exclusion codes are defined for identity conflict, source warning, missing
complete market, unsafe feature time, insufficient history, unsupported coverage,
bad outcome, duplicate target, prospective boundary and outside frozen period. In
the primary closing funnel, 4,221 targets lack a clean closing bookmaker market,
1,075 lack five prior results per team, and 734 otherwise eligible rows fall outside
the frozen periods. HIST1 already rejects identity conflicts and quality-warning
observations; clean alternatives on the same match remain usable.

Tests prove target and later matches are excluded; same-kickoff is not prior;
season-to-date stops before target; rolling windows are deterministic; target
statistics, outcomes, lineups and injuries cannot enter the football builder;
early/closing markets remain separate; post-A5 targets are rejected; consensus is
unchanged; universe membership and splits are deterministic; manifests reconcile;
gzip feature hashes replay deterministically; and HTTP is blocked.

The targeted HIST2 suite passed **24 tests**. The broader isolated SQLite suite
passed **253 tests** with both requests and urllib HTTP blocked. Full artifact
reconciliation confirmed unique IDs, manifest row counts and matrix hashes for all
three universes. `makemigrations --check --dry-run` reported no changes, Django's
system check passed, and `git diff --check` passed before commit.

The final read-only build processed 80,905 targets and constructed 76,684 closing
prototype rows in about 310 seconds. The memory-bounded writer peaked near 5.6 GiB
RSS, down from 10.1 GiB for the initial retained-row implementation. It performs one
bulk normalized-statistics query, one bulk lineup audit and uses an in-memory team
index—no target-row N+1. The frozen gzip matrices are the recommended preprocessing
cache; rebuilding for each experiment is unnecessary.

Large artifacts are gitignored under
`research/output/hist2/freeze_20260913_v1/`. They include three timing cohort
manifests, candidate-universe manifests and summaries, feature-availability tables,
three feature matrices, and a hash-bearing manifest. Compact committed measurements
are in [bv002b_hist2_measurements_20260913.json](bv002b_hist2_measurements_20260913.json).

## Decision and next task

The GO is based on an adequate primary universe, strict lagged football features,
explicit market timing, disjoint chronological evaluation, protected prospective
holdout, deterministic matrices and no unresolved serious leakage concern. It does
not require sparse optional features to be usable and grants no production claim.

**Exact next task: `BV-002B-EXP1 — Freeze and run controlled chronological
football-only and closing-market baseline experiments on UNIVERSE_A`, while keeping
Universe A's historical test and all B2 prospective outcomes sealed until their
pre-declared evaluation stages.**
