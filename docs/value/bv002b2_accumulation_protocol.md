# BV-002B2 — prospective accumulation and research adequacy

Policy **bv002b2-v1**. BV-002A remains CLOSED. This stage monitors locally stored
evidence; it does not fit models, calculate performance/profitability, optimize
edges, or authorize BV-002C. The initial post-A5 state is **ACCUMULATING** and
model experiments are **NO-GO**. The B1 pilot remains a separate descriptive
sample. Measurements: [initial compact report](bv002b2_measurements_20260912.json).

## Durable activation boundary and population

**2026-09-12T05:52:52.742979+00:00** is the first actual A5 collection start,
not the commit timestamp. The retained production JSONL record reports 13 HTTP
requests, nine first attempts and three retries, finishing at 05:52:58.759358.
Its newline-stripped SHA-256 is
`bb908ae8995dd38de2fd0ee9ef645aa2f88222ded7ed5ca2bef4243c0b00e3b0`.
The record is also retained in `bv002a5_measurements_20260912.json`; the final
closure explicitly signs off this activation. `football/research/eras.py`
freezes the timestamp and provenance. No A1 timestamp is invented: the equivalent
research eras are PRE_A5 and POST_A5, with UNOBSERVED and INVALID_DECISION sentinels.

An observation's era uses **actual snapshot captured_at**, including the actual
successful promotion time. Equality belongs to POST_A5. Kickoff and first-selection
time never assign a price observation's era. Unsupported/no-snapshot candidates
have no fabricated decision timestamp.

Two denominators are explicit:

- `decision_captured`: all retained post-A5 snapshot decisions, including empty
  and invalid-provenance snapshots that will be excluded from the primary cohort.
- `post_a5_candidates`: those decisions plus no-snapshot candidates whose durable
  **first selection** occurred after activation. The latter remain UNOBSERVED;
  selection time anchors only their monitoring day/week. These disjoint groups
  reconcile to the monitored denominator.

This is a stored-observation/first-selection population, not the collector's
A5 carried-backlog exit population. A pre-A5 first-selected, never-observed
candidate is not reassigned to POST_A5 merely because its kickoff or window exit
occurs later. Such records, pre-A5 observations, quarantine and legacy exclusions
remain in the full descriptive builder. This limitation must accompany missingness
interpretation; no claim is made about undiscovered fixtures or all global football.

The default B1 builder retains its kickoff population. The monitor additionally
extracts snapshots captured and states first selected between activation and the
evidence cutoff, including future kickoffs. This exposes pending decisions without
weakening primary eligibility. PostgreSQL uses REPEATABLE READ, READ ONLY. The
snapshot source is current database state: a supplied cutoff does **not** rewind
mutable scores, status, schedules, promotion state or Match.updated_at.

## Why the B1 pilot is insufficient

B1 had 2,207 labelled matches spanning September 2–11, all decisions pre-A5.
One weekend, changing acquisition policies, sparse leagues and absent independent
chronological evaluation periods cannot establish stable calibration. None of that
pilot is pooled into the post-A5 readiness gate. The B1 6–30h inclusive horizon,
identity/provenance/quarantine rules, same-bookmaker market completeness, proportional
de-vig and regulation-time FT outcome requirements remain unchanged. Additional row
metadata and manifest filters change serialization hashes, not B1 inclusion policy.

## Label lag and denominators

A row becomes maturity-eligible only when the **later of canonical and frozen
snapshot kickoffs is at least 48 hours before the evidence cutoff**. This
conservative operational buffer allows a daily results cycle plus an additional
day; it is not a measured guarantee of provider label latency. A trustworthy FT
label must still pass B1 and be present by the cutoff. The monitor distinguishes
captured decisions, canonical finished matches, trustworthy outcomes, primary
included rows before maturation, and mature included rows. A trustworthy early
label waits for the same maturity gate as its peers.

Future/recent rows are PENDING_MATURITY, outside readiness inclusion/missing-outcome
rate denominators. Matured scheduled or otherwise unlabelled matches remain visible
as missing outcomes. Pending price-quality diagnostics are separately reported in
`capture_coverage`; they must not be read as matured collector failure rates.
No labels are imputed and no matches are deleted or repaired.

Overall/daily/weekly inclusion rate is mature primary rows / mature candidates in
that group. Outcome completeness is trustworthy outcomes / mature candidates.
Undefined rates are JSON null, not zero. Market coverage for readiness is conditional
on mature primary rows; unlabelled captured market coverage is separate. Exclusion
primary reasons partition excluded rows; all-reason counts overlap. Rejected market
counts use bookmaker-market units, not match units.

## Readiness policy and rationale

These are prespecified conservative **research gates**, not empirically proven
sufficiency or effective independent sample sizes. Counts alone cannot grant GO.
400 independent Bernoulli observations would have worst-case standard error 2.5
percentage points (approximately five-point 95% uncertainty); dependence makes this
optimistic. A class count of 100 is only a basic support floor, not a calibrated
class estimate. Repeated weeks and diversified coverage address additional evidence
dimensions that increasing a single pooled count cannot resolve.

Both readiness levels require:

- At least 400 mature clean labelled rows and at least 50 HOME, DRAW and AWAY each.
- At least 10 leagues, top-five league share no greater than 80%.
- At least 80% of included matches with three or more complete 1X2 bookmakers.
- At least three of the five capture buckets with 25 or more included matches.
- Trustworthy outcome completeness at least 90% of matured candidates.
- Complete 1X2 on every primary row (an explicit B1 invariant).

**DESCRIPTIVE_READY** also requires at least 14 days between first and last included
decisions and two completed, label-mature, full post-A5 UTC weeks. This permits
characterizing distributions and missingness, not performance claims. The old pilot's
descriptive usefulness does not make this new prospective population ready.

**MODEL_EXPERIMENT_READY** also requires at least 77 days of included decision span,
12 completed label-mature full weeks, sufficient chronological partitions below,
and four recent completed weeks with at least 100 included rows each and no large
adjacent descriptive shifts. The span floor ensures observations extend across at
least 11 weekly intervals, rather than merely allowing empty calendar time to pass.
The split support gates are stronger than the pooled sample/class floors.

The 10/20-league and three-book floors provide breadth for a pooled experiment;
they do not establish league-level inference or independent bookmaker information.
Capture bucket support avoids characterizing one acquisition horizon as the entire
6–30h policy. Outcome completeness detects stalled result ingestion as well as
coverage/format effects; it is a research blocker, not automatically collector fault.
Threshold changes require a new documented policy version, never outcome-based tuning.
GO authorizes only the next controlled research stage, never production claims.

## UTC weeks and descriptive stability

Weeks are Monday 00:00 UTC to the next Monday, half-open, grouped by decision time
(or explicitly marked first-selection time for unobserved candidates). The initial
September 7 week is PARTIAL_ACTIVATION and never a full post-A5 week. Empty full
weeks remain in reports. Current partial weeks and ended-but-maturing weeks are
separate. A full decision week is COMPLETED only **78 hours after its end**:
maximum 30h capture horizon plus the 48h label buffer. The first full week starts
September 14; no calendar date by itself supplies sample support.

Each week reports considered/mature/included counts, pending maturity, inclusion
and outcome completeness, complete markets, league breadth/concentration, bookmaker
coverage/concentration, outcomes, horizons, primary/all exclusions and rejected
markets. Adjacent completed-week comparisons report simple signed deltas. Review
thresholds (absolute differences) are:

| Dimension | Flag above |
|---|---:|
| Inclusion, HOME/DRAW/AWAY frequency, top-five league share | 10 percentage points |
| Mean and median 1X2 overround | 2 percentage points |
| Mean and median complete bookmakers per match | 1.5 books |
| Each capture-horizon share | 15 percentage points |
| Each primary exclusion share of considered matches | 10 percentage points |

Comparisons below 100 included rows in either week are insufficiently supported.
All historical comparisons remain visible; the model gate uses the last three
adjacent comparisons (four weeks), so old reviewed shifts do not permanently block
later stable accumulation. Flags request investigation and block the current gate;
absence of flags is not proof of stationarity. No hypothesis tests or searching
for significant subgroups are performed.

## Chronological partition readiness

September 14–November 9 / November 9–23 / November 23–December 7 remains an initial
**candidate**, not a frozen dataset split. The deterministic helper proposes the
last 12 completed UTC decision weeks, divided into 8 TRAIN / 2 VALIDATION / 2 TEST.
Before 12 exist, it reports unmet future periods and returns no split IDs. Once
more accumulate, dates move by whole weeks without changing source code or consulting
outcome performance. Repeated readiness audits are not repeated model tests.

Require start < validation < test < end, post-A5 start, half-open disjoint periods
and unique match IDs. TRAIN labels must be observed strictly before validation,
VALIDATION labels strictly before test, and TEST labels strictly before test end;
late or missing label availability is purged. No late training target leaks across
a boundary. Each partition must have:

| Partition | Clean rows | Each 1X2 outcome | League support | Bookmaker support |
|---|---:|---:|---|---|
| TRAIN | 1,600 | 200 | 20 leagues with >=5 each | >=80% with >=3 books |
| VALIDATION | 400 | 100 | 20 leagues with >=5 each | >=80% with >=3 books |
| TEST | 400 | 100 | 20 leagues with >=5 each | >=80% with >=3 books |

The larger training floor scales with its four-times-longer calendar allocation;
validation/test retain separate support floors. The report returns evidence and
blockers but **no usable split** when any condition fails. At the next stage,
freeze the accepted source and split before any model comparison; once a test set
has been used, do not repeatedly move boundaries to improve results.

## Frozen consensus and market gates

Consensus version: `proportional-devig-component-median-renormalized-v1`.
For one match and each complete same-bookmaker market, compute raw probabilities
1/decimal_odds and divide by their sum. Take each outcome's median fair probability
across available bookmakers and renormalize that vector to sum to one. Every
bookmaker receives equal weight; no outcome, score, class label or fitted weight
enters this function. Bookmaker duplicates and inconsistent outcome order fail.
The function recalculates from odds rather than trusting supplied fair probabilities.

This transparent robust candidate limits the influence of a single outlying book;
it is not asserted optimal. One bookmaker is mathematically allowed but gives no
multi-book consensus evidence. No missing books or market outcomes are imputed.
Freeze this definition before later model comparisons. It applies to 1X2, O/U 2.5
and BTTS separately, using their frozen B1 outcome ordering.

Each market reports per-book complete match counts. Bookmaker-specific descriptive
support needs at least 100 matches across at least two completed weeks. Consensus
descriptive support needs 400 matches with >=3 complete books plus global descriptive
readiness. A future global calibration experiment additionally needs model readiness,
market-specific chronological partition support (including that market’s own outcome
classes and complete bookmaker counts), >=90% market coverage in every
partition and >=2,400 matches with >=3 books. These are coverage permissions;
no model performance or calibration estimates are calculated. Optional market
failure does not block a properly supported 1X2 experiment; it blocks that market.

## Commands, manifests and scheduling

```bash
.venv/bin/python manage.py build_value_research_cohort --report-only
.venv/bin/python manage.py build_value_research_cohort --era POST_A5 --report-only
.venv/bin/python manage.py build_value_research_cohort \
  --decision-after 2026-09-12T05:52:52.742979Z --decision-before 2026-10-01T00:00:00Z \
  --output research/output/post-a5-freeze
.venv/bin/python manage.py audit_value_research_readiness
.venv/bin/python manage.py audit_value_research_readiness \
  --source research/output/saved/source.json --output research/output/replay-readiness.json
```

Decision-after is inclusive and decision-before exclusive. Replay preserves source
cutoff; supplying an additional cutoff is rejected. The audit writes an atomic
compact report to `research/output/readiness/latest.json` by default. It includes
policy/consensus versions, evidence cutoff, activation provenance, git HEAD and dirty
state, implementation/source/cohort hashes, funnel/counts, daily/weekly evidence,
criteria, blockers and proposed partition evidence. A development measurement records
the parent HEAD plus implementation hash/dirty flag; it cannot contain its own future
commit hash. Source hashes identify evidence but do not reconstruct mutable source
state. Freeze a full B1 source only at meaningful milestones; do not export huge raw
sources with each daily audit. Large generated artifacts remain gitignored.

A **single installed user cron** runs at **06:15 host time, Europe/Kyiv**, through
`scripts/value_research_readiness.sh`. The checked-in cron fragment documents it.
The helper uses a separate nonblocking flock, logs locally and replaces only the
compact latest report. It neither takes the collector lock nor changes collector
schedules or quotas. Existing crontab entries were preserved; installation checked
for duplicate/differing readiness jobs. No Telegram integration or outbound messages
were added. The monitor imports no provider client and uses only stored local data.

## Initial evidence, operational milestone and verification

The initial report is scoped to its precise evidence cutoff. Post-A5 labels have
not yet matured and no full post-A5 week exists. Accordingly daily/weekly mature
inclusion rates, clean rows/day and rows/week are **not estimable**, not a measured
zero collection rate. The B1 reference's nine intervening calendar days, September
3–11, had 2,204 clean rows: about 244.9/day, or 1,714.2 per seven days by arithmetic.
Those are descriptive pre-A5 volumes only, not a forecast or a promised completion
date. Do not extrapolate an activation-day capture burst into future clean labels.

**Next manual adequacy review: at least four completed, label-mature, full post-A5
UTC weeks**, to inspect repeated weekly distributions and missingness. Continue daily
automatic monitoring meanwhile. The model gate still needs at least 12 full weeks
and every support/stability/partition criterion. The next stage must freeze an honest
chronological research dataset before fitting anything. No launch date is promised.

Deterministic tests cover era/cutoff edges, capture-time classification, pending and
matured labels, UTC/partial weeks, distribution reconciliation, blockers, insufficient
span/weeks, disjoint later test periods, split support, consensus invariance and
no HTTP on replay. A synthetic 12-week cohort reaches GO without policy changes;
empty elapsed weeks remain NO-GO. The safe suite blocks unmocked requests globally
and uses isolated in-memory SQLite, never standalone live-provider scripts.

Initial live cutoff: **2026-09-12T19:21:33.108704+00:00**. The monitor found
**1,357 candidates = 785 captured decisions + 572 unobserved post-A5 first
selections**. All 1,357 are pending maturity; zero are canonical finished, zero
have trustworthy final outcomes, zero are mature primary rows, and zero full weeks
are completed. The 520 clean available captured snapshots have 520 complete 1X2
matches (3,607 bookmaker markets), 520 O/U 2.5 (2,849), and 515 BTTS (2,511).
Their capture buckets 6–8 / 8–12 / 12–18 / 18–24 / 24–30h contain
**6 / 230 / 36 / 248 / 0**. These are unlabelled acquisition evidence.
Mature cohort market/outcome/horizon counts are all zero; outcome rates, league
concentration, bookmaker concentration and daily/weekly inclusion rates are undefined.
No adjacent completed-week stability comparison or usable chronological split exists.
All eleven model criteria currently block; exact actual/required evidence and every
partition blocker are in the machine report. DESCRIPTIVE_READY is also NO for
POST_A5; the full descriptive builder still includes the 2,207-row pre-A5 pilot.

Verification: **54 targeted / 170 broader safe tests passed**, migration drift
check reported no changes, shell syntax and `git diff --check` passed. No migration,
provider HTTP, model fitting, destructive DB operation, push or outbound message.
