# BV-002B1 — frozen prospective odds cohort and research protocol

**BV-002B1 COHORT NOT READY for value estimation. MORE DATA / POLICY WORK REQUIRED.**
The v1 extraction is reproducible and usable for descriptive exploration. Its
2,207 labelled matches span only about nine days, with at most 28 per league.
There is no defensible current train/validation/test evaluation. BV-002A remains
CLOSED; its GO authorized this research preparation, not a performance claim.
No models, fitted parameters, value estimates, ROI, staking or provider calls
were used in this task.

Policy version: `bv002b1-v1`. Database evidence cutoff:
**2026-09-12T14:30:25.357846+00:00**. Population begins September 2 00:00 UTC,
the earliest retained odds kickoff's UTC date. Repository baseline: `132ec57`.
There was no applicable AGENTS.md and the initial working tree was clean.
Relevant A1–A5 audits, the closure report, canonical/raw match models,
MatchStatistics, the collector's score/status mapping and odds provenance code
were reviewed. No schema or collector policy changed.

## Research unit and population

One included row is **one match + its single successful odds snapshot + the
actual capture decision timestamp + one eventual regulation-time label**.
The retained architecture has one `(match, T24)` row: empties can become one
terminal success, which is not subsequently refreshed. Empty attempts do not
form a stored odds time series. Multiple snapshots or duplicate research
identities are excluded; v1 never silently chooses the latest.

`decision_at = captured_at`. This is an observed-capture study, **not a fixed
T−24h study**. The T24 label has no timestamp authority. A later successful
promotion changes the retained decision time; no earlier successful price is
invented. Capture-time selection and changing retry policies can bias this sample.

The denominator comprises API-Football-mapped matches with current kickoff in
[start, as_of], plus matches whose frozen snapshot or collection-state kickoff
is in that interval, preserving reschedule-related exclusions. It is the stored
provider population, not all football matches worldwide. It includes unresolved,
ongoing and scheduled events for missing-outcome accounting. Separate finished
counts prevent conflating all candidates with completed matches. Start-day
observations are left-truncated; the last day is outcome-censored. Raw snapshots
outside the window can be retained as evidence for these candidates but cannot
bypass temporal rules.

Rows retain internal/provider fixture identity, tournament and season IDs/names,
country as stored, home/away IDs/names, frozen and canonical kickoffs, snapshot ID,
actual capture, derived capture horizon, source, provenance status, market and
bookmaker availability, separate outcome availability/labels, all exclusion
reasons and a source-candidate hash. Current competition/team descriptors are
**audit metadata, not proven time-versioned model features**.

## Primary inclusion and temporal rules

Require all of the following:

1. Unique match/fixture identity and exactly one T24 snapshot with `available=True`.
2. No persistent quarantine or known unsupported coverage.
3. Snapshot, durable-selection, current canonical and raw odds fixture/kickoff
   agreement; complete pages; no provider errors; matching raw availability,
   bookmaker/bet counts and fixture identity. Missing raw identity fails closed.
4. Timezone-aware timestamps; capture strictly before frozen kickoff; derived
   `(kickoff-captured_at)/3600` within **inclusive 6–30h**; stored hours agree
   within 1e−6h. Capture cannot exceed `as_of`; source update cannot exceed capture.
5. Trustworthy final FT outcome under the rule below, known in stored Match state
   by `as_of`.
6. At least one complete, valid same-bookmaker 1X2 market in this snapshot.

No kickoff/identity repairs, label-based odds selection, reconstructed capture
or wider collection window is allowed. Quarantine discovered later is a
conservative research exclusion and a potential survivorship mechanism, not an
as-at-decision feature. The exporter is a **current-state audit** with a cutoff;
`--as-of` does not rewind mutable database tables. Later overwritten scores,
metadata or promoted placeholders cannot be reconstructed by supplying an older
date. Replay the saved source to reproduce the original freeze. `Match.updated_at`
is only a conservative evidence-availability bound, not a provider event history.

## Exclusion taxonomy

`reason` is the first applicable code in this fixed order; `exclusion_reasons`
retains every applicable code. Primary counts partition the population; all-reason
counts overlap and must not be summed as excluded matches.

| Code suffix (prefix `EXCLUDE_`) | Meaning |
|---|---|
| DUPLICATE_IDENTITY | Repeated source identity, duplicate provider identity or multiple snapshots. Conflicting duplicate source content aborts the build. |
| PROVENANCE_QUARANTINE | Persistent state quarantine, irrespective of available odds. |
| FIXTURE_IDENTITY_CONFLICT | Missing/nonunique mapping or disagreeing snapshot/raw/state fixture ID. |
| KICKOFF_CONFLICT | Unexplained snapshot/raw/canonical/frozen-selection schedule mismatch; no reschedule repair. |
| PROVENANCE_INVALID | Malformed/missing raw provenance, pagination, response/count or label inconsistency. |
| TEMPORAL_INVALID | Invalid capture horizon/order/hours or source-update timing. |
| UNSUPPORTED_COVERAGE | Stored coverage explicitly false. Unknown support is not asserted unsupported. |
| UNKNOWN_ATTEMPT_STATUS | No snapshot, unfinished intent and no confirmed attempt. |
| FAILED_ATTEMPT | No snapshot despite a confirmed attempt; does not infer a specific provider failure. |
| LEGACY_NO_FIRST_OBSERVATION | No snapshot/attempt, known pre-A5 selection; all other reasons remain visible. |
| NO_AVAILABLE_ODDS | No snapshot or empty-only snapshot. Unselected matches have no fabricated attempt history. |
| UNSUITABLE_OUTCOME | Status, score, identity or format fails the regulation-outcome policy. |
| NO_FINAL_OUTCOME | Missing/not-yet-final score or no outcome evidence by cutoff. |
| MALFORMED_MARKET | No usable 1X2 and at least one malformed/conflicting/implausible 1X2 market. |
| INCOMPLETE_1X2 | No complete acceptable 1X2 bookmaker. |

`INCLUDED` means no exclusion code. A malformed bookmaker market is excluded at
market level and remains inspectable; a match may qualify using a different
independently complete valid bookmaker. No outcomes are filled across books.

## Outcome labels

The collector maps `FT`, `AET` and `PEN` to canonical `finished`; canonical scores
come from provider `goals`. **Canonical finished alone is insufficient.** V1
requires canonical finished plus raw `fixture.status.short=FT`, `elapsed=90`,
nonnegative integer home/away scores, and exact agreement among canonical scores,
raw goals and `score.fulltime`. Raw fixture date/ID, team IDs, league ID and
league:season mapping must also agree. Match update must be at/before `as_of`,
and kickoff must precede it. Any malformed or missing evidence is excluded.

Exclude AET/PEN, non-null extra-time/penalty score sections, abandoned, suspended,
interrupted, postponed, cancelled, awarded and walkover statuses. Exclude known
friendlies by competition name and non-90-minute elapsed formats; stored metadata
cannot establish all unusual formats. This conservative rule does not recover
regulation scores from AET/PEN. Two-leg ordinary FT fixtures are labelled by the
individual match's regulation score, never aggregate winner/qualification.

HOME if home > away; DRAW if equal; AWAY otherwise. Optional labels use the same
regulation score: O/U 2.5 from total goals >2; BTTS from both scores >0.
Scores and labels are target-only fields. Post-match MatchStatistics and raw
statistics are prohibited as pre-decision features.

## Market normalization and initial probabilities

The stored payload uses bookmaker `id`/`name`, bet `id`/`name`, and string decimal
`odd` with outcome `value`. The observed full-match identifiers are:

| Market | Bet ID / exact name | Required outcomes |
|---|---|---|
| 1X2 | 1 / Match Winner | Home, Draw, Away |
| O/U 2.5 | 5 / Goals Over/Under | Over 2.5, Under 2.5 |
| BTTS | 8 / Both Teams Score | Yes, No |

Require one block per bookmaker/market and one value per required outcome.
Reject duplicate blocks/outcomes, missing bookmaker identity, ID/name conflicts,
nonfinite/nonnumeric odds, odds ≤1, and explicit suspended/blocked/inactive
flags at bookmaker, market or outcome level. Unknown unrelated markets are not
combined. Other totals lines cannot complete the 2.5 line. No handicap markets
are normalized. Absence of a suspension flag does not establish tradability,
liquidity, limits or an executable price.

Prespecified review rule: odds >1000 or overround outside [0, 0.50] make that
market ineligible and flagged; these are conservative plausibility screens,
not claims that every such quote is impossible. No clipping or price correction.
The saved raw source retains rejected values for investigation.

For complete odds `o_i`: `p_raw_i=1/o_i`; `overround=sum(p_raw)-1`;
`p_fair_i=p_raw_i/sum(p_raw)`. This deterministic proportional de-vig is a
transparent initial baseline, not a claim of optimal margin removal.

## Measured coverage and exclusions

[Machine-readable measurements](bv002b_cohort_measurements_20260912.json)
contain full league/country/season/hour/date breakdowns, bookmaker league
concentration, reason counts, hashes and integrity checks. No counts are
hard-coded into the builder.

| Population measure | Matches |
|---|---:|
| All stored-population candidates | 6,111 |
| Canonical finished considered | 4,784 |
| Any prospective snapshot, all candidates | 4,053 |
| Clean available snapshots, all candidates | 2,709 |
| Trustworthy final outcomes, all candidates | 4,692 |
| Finished with any snapshot | 3,197 |
| Finished with clean available / complete 1X2 | 2,229 |
| Included labelled primary rows / complete 1X2 | **2,207** |
| Included with complete O/U 2.5 | 2,200 |
| Included with complete BTTS | 2,169 |

There are 3,904 excluded candidates: 2,836 no available odds, 463 no final
outcome, 454 unsupported coverage, 101 quarantine, 39 unsuitable outcome,
7 legacy never-observed and 4 other kickoff conflicts (primary reasons).
There are 1,419 missing/unsuitable outcomes across all reasons, 105 distinct
provenance/schedule exclusions and zero temporal-invalid rows. Overlapping
legacy/no-attempt counts must not override known unsupported or quarantine.

Included kickoff range: **September 2 22:30–September 11 22:15 UTC**.
Decision range: **September 2 16:13:42.206511–September 11 11:40:08.094462 UTC**.
Targets: 979 HOME, 506 DRAW, 722 AWAY. These are counts, not performance estimates.

| Capture horizon | Included |
|---|---:|
| 6–8h | 35 |
| 8–12h | 348 |
| 12–18h | 1,267 |
| 18–24h | 467 |
| 24–30h | 90 |

Capture horizon is undefined for never-captured matches; they remain in an
explicit missing/outside bucket. Do not infer what their capture horizon would
have been or compare this observed horizon distribution as if assignment were
random.

## Bookmaker coverage and concentration

| Bookmaker | Clean observed matches | Complete clean 1X2 | Included matches |
|---|---:|---:|---:|
| 1xBet | 2,608 | 2,604 | 2,121 |
| Bet365 | 2,496 | 2,496 | 2,039 |
| Marathonbet | 2,473 | 2,468 | 2,022 |
| Pinnacle | 1,958 | 1,953 | 1,623 |
| William Hill | 1,775 | 1,774 | 1,505 |
| BetVictor | 1,708 | 1,703 | 1,433 |
| Dafabet | 725 | 724 | 689 |
| Betfair | 840 | 839 | 680 |
| Betano | 793 | 793 | 628 |
| Superbet | 608 | 606 | 577 |
| Unibet | 523 | 523 | 501 |
| 10Bet | 420 | 420 | 407 |
| SBO | 340 | 334 | 269 |
| 888Sport | 136 | 136 | 129 |

Raw bookmaker count per clean match: mean **6.42**, median **6**. Complete 1X2
bookmakers per included match: mean **6.63**, median **6**. Forty-three matches
(1.95%) have one valid 1X2 bookmaker; 94.02% have ≥3; 76.57% have ≥5.
Bookmaker exposure HHI is **0.1023**, using bookmaker–included-match occurrences
as denominator. These overlapping bookmaker samples are not independent matches.
A large share of books may copy/correlate prices; bookmaker count is not effective
independent sample size. Book-specific league counts are in the manifest.

## Overround audit

For **17,373 acceptable 1X2 bookmaker markets across 2,709 clean matches**:

| Statistic | Overround |
|---|---:|
| Mean | 9.560% |
| Median | 9.934% |
| p10 / p25 | 5.746% / 7.724% |
| p75 / p90 | 11.226% / 12.118% |
| Min / max | 0.341% / 21.057% |

Four malformed 1X2 markets were rejected (1xBet/Marathonbet for matches 636170
and 637729). One 1xBet 1X2 market for match 1094124 had Home 1.08 / Draw 60 /
Away 44, giving negative overround, and was flagged/excluded. There were also
507 incomplete markets across the three normalized market types. All these
matches still had another valid 1X2 bookmaker. The manifest separately reports
included-only overround and the flagged underround; the descriptive distribution
above excludes rejected markets and is not a fitted baseline evaluation.

## Missingness, concentration and adequacy

There are **329 included leagues**; the largest is MLS with 28 matches, followed
by Championship and National League–South with 22 each. The top five contribute
4.98%, top ten 9.02%; league HHI is 0.00437. Those same ten leagues represent
only about 3.88% of all considered matches, demonstrating selection even though
global league concentration is low. Stored data has no trustworthy numeric
popularity/tier variable. The observed leaders include lower divisions; it does
not support a blanket claim that this is a representative major-league sample.

Examples of included/considered counts: MLS 28/29, Eerste Divisie 18/19,
England 148/517, Sweden 97/154, Argentina 82/125, World 61/238. Country strings
are stored metadata and can mix country codes and names; no unsupported
geographic harmonization is applied. Season identities remain separate.
Missingness is therefore associated descriptively with competition and country;
this is not a causal regression or a missing-at-random test.

Daily included counts: Sep 2–11: **3, 82, 243, 658, 514, 114, 124, 129, 105, 235**.
The opening partial day, a single heavily represented weekend, quota/collector
regime changes (A1 through A5), and the censored September 12 outcomes all prevent
stationarity claims. The 12–18h capture bucket dominates. Missing bookmakers
are assessed conditionally on clean observed odds, since absent snapshots reveal
no bookmaker universe. No missing price is imputed; future paired book comparisons
must use a common match intersection and report the reduced denominator.

All included decisions predate A5 activation: **1881 before A1 and 326 from A1 to pre-A5; zero post-A5 labelled rows**. The clean snapshots are admissible under the stated integrity rules, but A5 closure does not retroactively remove earlier acquisition selection effects. Post-A5 outcome-complete collection must be assessed in future freezes.

Adequacy assessment:

- **Descriptive market analysis:** feasible globally on this frozen pilot, with
  explicit exclusions and no population-wide generalization.
- **Calibration:** at most exploratory pooled plots in later work; only 506 draws,
  sparse per-bin/per-league counts, one weekend and correlated matches/prices.
  Even 100 independent observations in a bin would have a worst-case binomial
  standard error near 5 percentage points; actual dependence makes this optimistic.
- **Simple baseline evaluation:** algebra/normalization is testable now; stable
  out-of-time performance comparison is not established.
- **League-specific research:** insufficient for stable inference; 28 is the
  largest league sample. Pooling does not create league-level evidence.
- **Train/validation/test:** insufficient calendar coverage for an honest three-way
  model-development cycle. More collection time and an adequacy review are required.

## Frozen future chronological protocol

Current data are **PILOT_DESCRIPTIVE**, with no fabricated three-way partition.
There is no fitting or held-out performance claim on this freeze.

Planning target: at least **12 complete future weeks**, containing multiple
rounds/weekends and monitored collection-policy stability. This is a scheduling
objective, not a universal sufficient sample size. Proposed UTC decision intervals:

- TRAIN: September 14–November 9, 2026 (8 weeks).
- VALIDATION: November 9–November 23 (2 weeks).
- TEST: November 23–December 7 (2 weeks).

Intervals are start-inclusive/end-exclusive. Recheck actual counts, label lag,
classes, leagues and bookmaker availability before opening validation or fitting.
If inadequate, extend collection and version boundaries **before observing test
results**. These are future collection plans, not populated partitions today.
The current pilot remains descriptive. Do not use random shuffle. Equal decision
timestamps stay together; one match can never occur in multiple partitions.

The deterministic helper partitions by `decision_at` and purges train labels
not observed before validation start and validation labels not observed before
test start; missing label-availability timestamps are also purged. Future feature fitting must additionally embargo unresolved matches,
fit transforms exclusively on training data and enforce historical availability
at every decision. The helper alone is not an evaluation or feature pipeline.
Once modeling begins, freeze the final test IDs/cutoff and leave the test untouched
until the final preregistered evaluation; no threshold, bookmaker or feature
selection on test results.

## Baseline and future value definitions

Candidate A: evaluate bookmaker-specific baselines separately for every eligible
bookmaker, with sample counts and common-match paired comparisons. Do not select
a book by best observed performance. Candidate B: a consensus over the same
snapshot's complete bookmakers, with equal bookmaker weights. Future initial
consensus: median of each class's bookmaker de-vig probability, then normalize
the three medians to sum to one. Report book count; a one-book consensus equals
that book. Prespecify ≥3-book sensitivity analysis and acknowledge dependence.
Neither candidate is declared superior.

Baseline 1 is raw `1/odds`, primarily an overround/price diagnostic: its vector
does not sum to one and must not be passed off as a coherent multiclass forecast.
Baseline 2 is proportional de-vig per bookmaker. Baseline 3 is the normalized
median consensus above. Compare future Magicscore probabilities against valid
simplex baselines 2/3 using multiclass log loss `-mean(log(p_true))`, multiclass
Brier `mean(sum((p_i-y_i)^2))` (sum, not divided by three), and classwise calibration
with bin counts and uncertainty. Accuracy is secondary descriptive information.
Use match-level paired evaluation; never count bookmakers as independent targets.
Do not tune against an aspirational 80% accuracy target.

Future definitions only: `edge_i = p_model_i - p_market_fair_i`;
`EV_i = p_model_i * decimal_odds_i - 1`. Neither is computed in this task.
A positive estimated quantity would still require uncertainty, executable-price,
cost and independent evaluation work. No recommendations, staking, bankroll,
Kelly, ROI or profitability claims are authorized here.

## Leakage checklist for later feature engineering

| Proposed class | Requirement at each decision timestamp |
|---|---|
| Prior results/goals/form | Only earlier completed matches whose result was available; exclude target match. |
| Prior xG/statistics | Lag by match and publication/ingestion availability; mutable current statistics alone are insufficient. |
| Standings | Reconstruct using only eligible prior matches; current/final season tables are unsafe. |
| Injuries | Need publication/capture timestamps ≤ decision, with historical versions. |
| Lineups | Use only versions published/captured by decision; later announcements are excluded. |
| Earlier odds | Need actual saved captures ≤ decision; terminal T24 rows cannot fabricate earlier prices. |
| Final score/post-match stats | Target/evaluation only, never target-match input features. |
| Closing odds/later news | Prohibited as decision-time features when captured/published later. |
| Aggregates/scalers/encoders | Exclude target/future matches; fit parameters only on training partition. |
| Identity/schedule metadata | Audit annotations now; feature use requires point-in-time schedule/identity evidence. |

The builder emits only observed odds probabilities plus target and audit metadata;
it does not implement any historical feature class. Future features require an
availability timestamp, derivation lineage and leakage test, not merely an event
date. Mutable RawMatchData is one current provider/type record with fetched time,
not a complete point-in-time history.

## Reproduction, artifacts and validation

Database mode, no HTTP and PostgreSQL REPEATABLE READ READ ONLY:

```bash
.venv/bin/python manage.py build_value_research_cohort \
  --as-of 2026-09-12T14:30:25.357846+00:00 \
  --start 2026-09-02T00:00:00+00:00 --output research/output/new_freeze
```

That command reruns policy on current database state. To reproduce this exact
freeze after database changes, replay its immutable source:

```bash
.venv/bin/python manage.py build_value_research_cohort \
  --source research/output/bv002b1_20260912_source/source.json \
  --output research/output/new_replay
```

`--report-only` prints the manifest without writing. Outputs never overwrite an
existing directory. JSON only avoids adding Parquet dependencies. Local artifacts:

- Source: `research/output/bv002b1_20260912_source/source.json` (~753 MiB).
- Final export: `research/output/bv002b1_20260912_release/cohort.json` (~23 MiB).
- Included and excluded rows: same directory, `rows.json` (~33 MiB).
- Full manifest: same directory, `manifest.json`; source reference: `source_reference.json`.

All full artifacts are ignored by git. The committed compact measurements include
counts, hashes and breakdowns, not the full dataset. A replay references the
original source rather than duplicating hundreds of MiB; preserve/move both
source and export together. Metadata records build time, cutoff, policy, git HEAD,
working-tree dirtiness and exact builder/source/row SHA-256 hashes. The initial
build honestly names baseline `132ec57` plus dirty implementation/code hash;
the task's final local commit identifies the versioned builder. Generation time
and git metadata may differ on replay; source and row hashes must match.

32 targeted research tests and the 148-test broader safe suite pass, with external
HTTP globally blocked. Tests cover inclusion, temporal/provenance/status/attempt
exclusions, 1X2 and optional line completeness, malformed/suspended/duplicate
markets, bookmaker isolation, target mapping, de-vig, counts, replay, chronological
ties and label-availability purging. Migration drift is absent. No shell or schema
files changed. `git diff --check` passes. PostgreSQL extraction performs no writes;
SQLite tests do not establish concurrent collector behavior, which is unchanged.

**Exact next task:** BV-002B2 — continue ordinary prospective collection, monitor
cohort coverage and outcome completeness through repeated full weeks, then freeze
a new version and approve the chronological evaluation boundaries after an
adequacy review. No model fitting or value estimation until that review passes.
