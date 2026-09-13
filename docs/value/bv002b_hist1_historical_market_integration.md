# BV-002B-HIST1 — external historical market integration

**BV-002B-HIST1 READY FOR HISTORICAL RESEARCH COHORT.** Evidence date: September 13,
2026; policy `bv002b-hist1-v1`. This approves an internal, descriptive historical
cohort and its reproducible import. It does not approve model fitting, calibration
claims, profitability estimates, or production use. BV-002B2 remains independent:
**ACCUMULATING; MODEL EXPERIMENTS NO-GO**. Its code and scheduling are unchanged.

The interrupted worktree, completed downloads, original pilot, and identity freeze
were preserved. The baseline is `8b85c7020148ed2751db8e3f3eb30c106c6a9d0d`.
No applicable AGENTS.md was found. No Match, odds snapshot, collector, database
schema, provider quota, product endpoint, cron, or Telegram integration changed.
No push was performed. This stage creates neither models nor train/validation/test
partitions.

[Measurements and review](bv002b_hist1_measurements_20260913.json) contain full
matching breakdowns by season, country, division, competition and temporal class,
market descriptions, artifact hashes and the review decision.
[Source manifest](bv002b_hist1_source_manifest_20260913.json) records all 727 files.
Large team-level breakdowns and field inventories are kept locally with hashes.

## Official source, retrieval and licensing boundary

Only official [Football-Data archive pages](https://www.football-data.co.uk/data.php),
[Notes](https://www.football-data.co.uk/notes.txt), country indexes, and the
[fixtures timing description](https://www.football-data.co.uk/matches.php) establish
column meanings. Their original bytes and retrieval metadata are retained locally,
including the original Notes SHA-256:
`6ecd41a98ad2751372817e7e6f1709bfeb433c53dd9aeda330fd926a5471452d`.
The source provides no immutable archive release ID; URLs, retrieval timestamps,
HTTP Last-Modified/ETag where supplied, byte sizes and SHA-256 identify this freeze.

All **727 discovered CSVs were successfully downloaded and reverified**; zero
missing, incomplete or corrupt cached files remain. CSV bytes total 68,839,702.
Retrieval ran from `2026-09-12T19:30:10.887295+00:00` through
`2026-09-12T19:43:50.573112+00:00`. Resume required no redownloads. Notes, data.php,
27 country pages and matches.php supply 30 retained documentation records. A
separate `new/notes.txt` was not available; its absence does not invent a second
dictionary. The official main archive page explicitly describes the extra-country
files as results and closing 1X2 odds.

The source is external research data. Free downloading is not evidence of a right
to redistribute raw rows through a commercial Magicscore API. This task retains
attribution and provenance for internal research only. Raw CSVs, Notes, HTML and
normalized datasets are gitignored and are not served by product endpoints.
Commercial redistribution and licensing require separate review before product
use. No permission to resell or republish the archive is asserted here.

## Inventory and schema discovery

The freeze contains **305,082 nonblank CSV records**, covering source dates
**1993-07-23–2026-09-10**, 27 countries and 38 division codes. This is a record
count before identity/quality exclusions, not a count of verified unique fixtures.
Blank records are separately inventoried and excluded from that denominator.

| Schema family | Files | Scope |
|---|---:|---|
| EUROPEAN_LEGACY | 535 | Pre-2019/20 European season files; schemas vary within this family |
| EUROPEAN_EARLY_AND_CLOSING | 176 | 2019/20 onward, with separate field families |
| EXTRA_LEAGUE_CSV | 16 | Multi-season country files, generally from 2012; China from 2014 |

The 711 European files cover 34 season directories, 1993/94–2026/27, across
22 divisions. Some older files contain results without odds. The 16 additional
countries are Austria, Argentina, Brazil, China, Denmark, Finland, Ireland,
Japan, Mexico, Norway, Poland, Romania, Russia, Sweden, Switzerland and USA.

There are **110 distinct header fingerprints and 110 interpretation fingerprints**
in this archive. The implementation fingerprints both the header and interpreted
market specifications: identical column names in different timing eras must not
silently share semantics. `inventory.json` retains complete column lists, odds
families, individual column groups, result/stat columns, unknown columns, encoding,
blank counts and per-file date coverage. `market_inventory_by_file.json` gives
observed, complete and clean counts for every market/timing/source-prefix group in
every file, including files with no safely matched fixtures.

Known schema problems remain unresolved: five Greek files from 2000/01–2004/05
use undocumented HT/AT identity headings; 2004/05 D2 contains duplicate bookmaker
columns. They fail closed. BFE totals/handicap, SKB variants and HxG/AxG are present
but undocumented by the retained dictionary and remain unmapped. No unambiguous
BTTS market was discovered. No field meaning was supplied from fuzzy guessing.

## Temporal contract and compatibility with Magicscore

| Historical class | Evidence and meaning | Permissible interpretation relative to 6–30h |
|---|---|---|
| EARLY_COLLECTED | European first set since 2019/20, collected after opening on the source's weekly schedule | Potentially useful earlier-market research; no known per-match lead time and no 6–30h equivalence |
| PRE_CLOSING | Earlier European non-C columns | Historical pre-closing market research; lead time unspecified |
| CLOSING | C after the bookmaker/aggregate abbreviation; Pinnacle 1X2 back to 2012/13; extra-country closing files | Closing-market structure/calibration research; a later information set than the intended live decision |
| UNKNOWN_HISTORICAL_TIMING | Unsupported field/season timing combinations, retained with a warning if encountered | Audit only until documented; zero observed in this freeze |

**EARLY_COLLECTED is not a literal opening quote.** The weekly collection schedule
(Friday afternoons for weekend fixtures, Tuesday for midweek) does not establish
an individual observation timestamp. The source's collection-time wording does
not establish a timezone for every CSV kickoff field. Date is parsed as documented
dd/mm/yy or dd/mm/yyyy; original date and time strings remain available.

Every historical observation has `captured_at = NULL` and
`source_capture_timestamp = NULL`. Each source match has `source_timezone = NULL`
and `source_kickoff_at = NULL`. An accepted match separately carries the stored
API-Football canonical kickoff as identity metadata. No timezone-aware source
kickoff is fabricated and no historical price is assigned T24 or a 6–30h horizon.
All 80,905 accepted rows and their 1,449,403 observed market groups were checked
for these invariants.

### Pinnacle source warning

The preserved source warns that its Pinnacle public-API odds became systematically
stale from **2025-07-23**, affecting both pre-closing and closing odds. Pinnacle
fields with source match date on/after that date retain
`SOURCE_QUALITY_WARNING_PINNACLE_STALE_PERIOD`. Since capture timestamps are absent,
this uses match date as a conservative screening proxy, not an exact onset claim
for each quote. Missing match dates receive a separate unknown-date warning.

The warning appears on **19,359 observations across source records**, including
**10,344 observations in safely matched rows**. Complete prices remain in the
local audit/cohort with their flags, but are not clean markets or eligible inputs
through `market_features`. Other bookmakers are not flagged by association.
The source also says Pinnacle was removed from its average/maximum calculations;
aggregate composition may therefore shift across this date and is not reconstructed.

## Competition and team identity policy

`competition_map.json` freezes each official division, country, provider league
ID, internal tournament ID, source name, evidence and season rule. It is based on
retained provider identity evidence and official country/division links, never
fuzzy tournament names. `season_mapping_audit.json` lists accepted source seasons
to internal season IDs and counts. Source season start year must equal raw
API-Football league season. Year/year seasons must be consecutive; a wide date
envelope allows delayed 2019/20 play but cannot override a season disagreement.
The 21 observed season conflicts, including J1's changed 2026/27 convention,
remain rejected; HIST1 does not improvise a new mapping.

Additional-country CSV League/Country fields must agree with the mapping.
Argentina Copa De La Liga Profesional and Switzerland Challenge League records
are excluded from their top-league mappings. Lower European divisions use their
own explicit provider IDs; renamed source divisions do not automatically acquire
other competitions or playoff identities. Spain's mapping includes retained
canonical tournament/country evidence where tournament raw provider metadata is
absent; every accepted fixture still requires raw provider league/country evidence.

Matching proceeds in this order:

1. Reject source structural/semantic errors and duplicate identity keys. Never
   silently choose one of conflicting source rows.
2. Generate candidates in the mapped provider competition on the same source date
   as the canonical kickoff's stored UTC date. This is **coarse date agreement**,
   not an assumption that the source date/time is UTC. Adjacent dates are suggestions
   for review only; no midnight/timezone adjustment is automatically accepted.
3. Require both home and away names to match normalized canonical or raw provider
   names, or an explicit country-scoped alias tied to the provider team ID.
   Normalization removes accents, case and punctuation differences; it does not
   remove FC/AFC suffixes or invent abbreviations.
4. Multiple identity candidates produce MATCH_AMBIGUOUS **before looking at scores**.
   SequenceMatcher only generates review suggestions; neither fuzzy similarity nor
   agreeing scores can rescue an unresolved identity.
5. A unique identity must also have consistent provider fixture ID, raw/canonical
   kickoff, mapped tournament/country/season, provider team IDs and trustworthy FT
   status. Require canonical finished, raw FT elapsed 90, no extra-time/penalty
   scores, and agreeing nonnegative integer source/canonical/raw goals/fulltime.
   A conflicting result rejects the link rather than repairing either provider.
6. Accepted internal match IDs must be one-to-one across the whole source corpus.

Only four aliases are enabled: Man City → provider team 50, Man United → 33,
Nott'm Forest → 65 and Stoke → 75. Their repeated, inspected pilot evidence is
committed in `team_aliases.json`. No other alias or fuzzy auto-acceptance was added
for the sake of increasing recall. Exact matching includes stored raw names when
canonical display names differ, for example Liverpool versus Liverpool FC.

Scores are **post-event identity checks and targets only**. Their use is explicitly
marked in matching metadata. `market_features()` has an odds-only allowlist and
cannot expose results, scores, matching evidence or post-event match statistics.
Canonical names and season metadata are also not asserted to be historical
as-at-decision feature values.

## Pilot, full matching and review

The four E0 files (2010/11, 2018/19, 2024/25, 2025/26) reproduce the verified pilot:
1,520 records; 909 exact + 312 aliases = **1,221 accepted (80.33%)**; 298 outside
stored date coverage and one result conflict. Blackburn–Manchester United on
2011-05-14 remains rejected: source/canonical/goals are 1–1 but raw fulltime is
1–0. This behavior is intentionally unchanged.

The full audit reused the **166,646-row** read-only identity export, retrieved
`2026-09-12T19:38:20.996542+00:00`, without regenerating it. Its SHA-256 remains
`4b917b68a8aab14745dcdb797804109c651d81bfdc9e0f0e6771f216c23953cc`.

| Matching evidence | Records |
|---|---:|
| Source records | 305,082 |
| Source rows with same-date competition candidates | 161,688 |
| Candidate row/identity pairs (not unique fixtures) | 885,426 |
| MATCH_EXACT | 78,643 |
| MATCH_VERIFIED_ALIAS | 2,262 |
| MATCH_UNIQUE_HIGH_CONFIDENCE / fuzzy accepted | 0 |
| MATCH_AMBIGUOUS | 0 |
| MATCH_NOT_FOUND | 190,435 |
| MATCH_CONFLICT | 33,742 |
| Accepted unique internal matches | **80,905 (26.5191% of all source records)** |

Of the not-found records, 109,763 have no same-date competition candidates and
80,672 have candidates but no accepted exact/verified alias identity. Missing
candidate dates are not all proven to be outside archive coverage. Sparse leagues,
unresolved names, temporal coverage and source errors make this a selected sample;
a high match percentage is not an objective and no representativeness is claimed.
Accepted dates span **2011-03-29–2026-09-10**, across all 38 mapped divisions.

The full review inspected **128 unique records**: deterministic hash-selected
samples of 20 in each of four populated classes, an accepted example from each
of 38 divisions, and examples of every conflict reason/source flag, deduplicated.
Original fields were compared with canonical and raw provider identity/score
records. No incorrect accepted identity was found. Unresolved plausible aliases
remained unresolved. Rejected examples include cancelled Bordeaux–Rodez, a raw
Getafe–Valencia kickoff disagreement, J1 season disagreement, cup/tier mismatches
and malformed source schemas. There is no observed ambiguous or high-confidence
accepted class to sample; deterministic tests exercise ambiguous rejection.

This was Codex's repository review, not an independent second-reviewer study or
statistical guarantee of zero false matches. `review_samples.json` preserves
inspectable evidence locally. Compact committed review references contain source
file/row and internal IDs rather than redistributing raw odds. A separate scan
checked uniqueness, canonical date/result agreement and timestamp invariants
across every accepted row.

## Market normalization and descriptive coverage

Markets are constructed within one source match, bookmaker/prefix, market and
temporal class. HOME/DRAW/AWAY or over/under fields are never borrowed across
books or early/closing families. Duplicate field columns and duplicate Pinnacle
P/PS families cannot become clean observations. Incomplete, nonnumeric, nonfinite
or decimal odds <=1 are flagged, not repaired. Completeness requires all market
components (and a valid AH line). Clean additionally requires known timing and
no quality flags. Underround, overround >0.5 and odds >1000 are conservative audit
screens fixed without outcomes; these are review thresholds, not statistical
proofs of corruption. Flags and original source price strings remain available.

For complete 1X2 and O/U 2.5: `p_raw = 1 / odds`, overround = `sum(p_raw) - 1`,
and proportional `p_fair = p_raw / sum(p_raw)`. AH retains its explicit home line,
implied values and overround, but no misleading binary fair probabilities for
push/quarter settlements. No outcomes select bookmakers or timing families.

| Matched fixture coverage, union across timings | Complete, before warning screens | Clean, any identity kind | Clean, individual bookmaker |
|---|---:|---:|---:|
| 1X2 | 80,866 | 80,859 | **80,705** |
| O/U 2.5 | 59,923 | 59,916 | 29,412 |
| Asian handicap | 59,823 | 59,812 | 29,411 |
| BTTS | 0 | 0 | 0 |

The all-kind columns include aggregates/exchange where supported, so are not
individual-bookmaker sample counts. The output cohort has 80,905 accepted identity
rows, including rows without clean odds; later research must explicitly select
clean observations. There are **1,449,403 observed market groups**, 1,449,326
complete and **1,388,672 clean**, across all markets and identity kinds.

| Timing class | Clean bookmaker 1X2 fixtures | Clean bookmaker 1X2 observations | Clean all-market/all-kind fixtures |
|---|---:|---:|---:|
| EARLY_COLLECTED | 29,400 | 171,332 | 29,400 |
| PRE_CLOSING | 30,527 | 234,367 | 30,528 |
| CLOSING | 76,684 | 219,094 | 76,837 |
| UNKNOWN_HISTORICAL_TIMING | 0 | 0 | 0 |

These timing rows **overlap by match** and must not be summed as independent
labelled fixtures. Literal opening quotes have no supported sample. Closing is
much broader because the additional-country archive is closing-only.

O/U clean bookmaker fixtures are 29,384 early and 29,405 closing. AH clean
bookmaker fixtures are 29,328 early and 29,397 closing. Older pre-closing secondary
coverage here is aggregate-only: 30,500 O/U and 30,396 AH fixtures. Detailed
market/timing/kind counts are in the measurements, with source-prefix frequencies
and file-level counts in the local inventories.

There are 18 clean **source bookmaker labels**, plus Betfair Exchange and four
explicit aggregates (Betbrain average/maximum, Market average/maximum). VC Bet and
Betvictor are retained historical names of the same renamed brand, not independent
competitors. Betfair sportsbook and exchange remain distinct; exchange prices do
not assert commission-adjusted executability. Maximum/average prices are synthetic
aggregates, never a bookmaker's joint executable market. The source changes
aggregate providers/composition across eras; no constituent identities are inferred.

The largest clean bookmaker fixture coverages across markets/timings are Pinnacle
70,569, Bet365 61,538, Bet&Win 58,101, William Hill 53,642 and VC Bet 51,229.
These counts overlap and are coverage, not trading volumes or independent samples.

Clean bookmaker 1X2 overround mean/median: pre-closing **6.562% / 6.484%**,
early **6.421% / 6.180%**, closing **5.599% / 5.598%**. These are descriptive
mixtures across different leagues, books and years after screening, not a causal
comparison or performance score. Bet365 has 29,347 clean paired early/closing
1X2 fixtures; mean absolute component change after proportional de-vig is
**0.01888**. The pairing uses the same bookmaker and match and no outcomes.
There is no literal opening-to-closing measurement.

## Source quality findings

Conflict reason counts overlap: 32,709 SOURCE_QUALITY_CONFLICT; 922 competition
conflicts; 75 non-FT outcomes; 55 result conflicts; 21 season conflicts; one raw
kickoff conflict. The disjoint MATCH_CONFLICT total remains 33,742.

Source flag counts also overlap: 31,836 row-width mismatches; 1,142 unsupported
identity schemas; 1,143 missing team-name records; 306 duplicate-column records;
1,061 identity-key collision flags; five invalid/missing results; and one each
invalid/missing date, division conflict and season/date conflict. Identity-key
collisions include missing identities in unsupported Greek schemas; they are not
1,061 independently verified conflicting real fixtures. Exact duplicate parsed
rows have a separate detector (zero observed flags in this freeze). No questionable
record was silently repaired. Ragged historical rows often involve empty padding;
HIST1 deliberately rejects width mismatches pending a separately documented format
rule instead of assuming alignment to increase sample size.

Across all source market groups: 111,066 underround flags, 637 extreme overround,
53 incomplete markets, 65 malformed odds and 197 missing/invalid AH lines. In
safely matched rows these counts are 50,032 / 287 / 7 / 14 / 58, respectively.
Pinnacle warning counts are reported above. Maximum-price aggregates can naturally
be underround; that flag is not automatically a source mistake. Clean distribution
summaries are conditional on these screens, and flagged observations remain
available for explicitly scoped source-quality research.

## Reproduction, storage and review gate

`football/research/historical_markets/` owns source retrieval, schema policy,
normalization, matching, market descriptions and audit. `database.py` is an
optional read-only identity exporter, not part of the default build. PostgreSQL
exports use REPEATABLE READ, READ ONLY. The existing freeze is reused here.
No `ApiFootballOddsSnapshot` imports, inserts or schema changes are involved.

Run from the repository root using the existing environment:

```bash
# Offline full replay; use a NEW output directory, never overwrite a freeze.
.venv/bin/python manage.py build_historical_market_cohort \
  --output research/output/hist1/replay_20260913

# Entire audit with no output or database writes and no HTTP.
.venv/bin/python manage.py build_historical_market_cohort --report-only

# Reproduce the bounded pilot from the same local source/identity files.
.venv/bin/python manage.py build_historical_market_cohort \
  --only-files mmz4281/1011/E0.csv mmz4281/1819/E0.csv \
    mmz4281/2425/E0.csv mmz4281/2526/E0.csv \
  --output research/output/hist1/pilot_replay
```

Only the separate source CLI uses HTTP. `--download-discovered` checks metadata
and SHA-256 before fetching missing/corrupt files; valid cache entries are reused.
`--refresh` is explicit, uses conditional requests where possible, and retains
changed previous bytes under `versions/`. Retrieval is restricted to official
HTTPS hosts, including redirect validation. Failed downloads do not replace valid
cached files. New discoveries or changed Notes/mapping/identity evidence require
review; unchanged Notes hash is required by the builder. No automatic historical
redownload or historical job is installed, and none consumes API-Football quota.

The normalized datasets are deterministic for frozen inputs and policy. JSON key
order and gzip timestamp/name are fixed; synthetic replays and the final full-archive replay produced identical
compressed bytes. All six full-build artifacts matched SHA-256 across the original
build and the final replay after the cache-repair fix. Manifests additionally record the actual build HEAD and dirty
state plus implementation SHA; operational metadata can legitimately differ after
a commit. The initial build records baseline HEAD with uncommitted HIST1 code,
rather than pretending that the code was already committed.

The importer reports `PENDING_MANUAL_SAMPLE_REVIEW` by design. That is its automated
state, not the final reviewed decision. The measurements and local `review.json`
record HIST1 readiness bound to the exact input, implementation and cohort hashes.
A new corpus or changed policy invalidates this review and requires fresh samples.
The integration gate requires documented source/temporal semantics, fail-closed
identity with acceptable reviewed precision, meaningful clean coverage, separation
from prospective data and reproducibility. It does not require historical timing
to equal prospective timing or approve fitting merely because rows exist.

## Verification

**32 HIST1 tests passed**, using synthetic data and HTTP guards. They cover schema
and timing eras, semantic fingerprints, exact/verified alias matching, ambiguity
before score checks, raw identity/result conflicts, date-only and adjacent-day
handling, null timestamps, isolated book/timing families, complete/incomplete and
malformed markets, AH lines, aggregates, underround/extremes, Pinnacle cutoff,
feature/target separation, deterministic matching, duplicate fields/families/rows,
cache reuse, Notes changes, manifests, gitignored raw files and an offline command
with byte-identical replay.

The broader safe suite passed **202 tests**, covering prospective collection,
API-Football global/recent paths, odds diagnostics, BV-002A3/A4/A5, B1 cohorts,
B2 readiness, HIST1 and safe Telegram handling. Tests ran against isolated
in-memory SQLite. Both requests and urllib HTTP were explicitly blocked for the
broader suite. No production DB tests or data mutations were performed.
Migration drift: `makemigrations --check --dry-run` returned **No changes detected**.
`git diff --check` passed.

The temporary settings contained only the normal settings import, an in-memory
SQLite DATABASES override and a fast test password hasher. Equivalent isolated
settings can reproduce these checks; do not point broad tests at the live DB.
The HIST1 tests themselves use SimpleTestCase, which disallows database queries.

## Allowed future work and next task

Allowed after a separate HIST2 protocol review: historical outcome-model research
using features demonstrably available at the stated decision time; timing-stratified
bookmaker calibration, market-baseline and de-vig studies; league/bookmaker
structure studies; and historical pretraining/research followed by independent
prospective validation. These are candidate future uses, not experiments executed
or unconditionally approved by HIST1. Any model/split needs its own eligibility,
feature availability, sample-support and leakage checks.

Prohibited claims/uses include closing-price inputs presented as 12h-available
features; comparisons pretending historical closing prices and Magicscore 6–30h
prices were contemporaneous; fabricated capture timestamps; outcome/matching or
post-event statistics in decision features; unreviewed Pinnacle stale-period
reference markets; pooling this cohort into B2 readiness; fitted performance,
profitability or commercial raw-redistribution claims from this task.

**Recommended next task: BV-002B-HIST2 — freeze a timing-stratified historical
research and feature-availability/leakage protocol.** Select adequately supported
league/season/bookmaker strata from this reviewed freeze, quantify selection and
timing differences, define legitimate targets/features, and justify chronological
evaluation periods before controlled experiments. Keep prospective validation as
an independent later gate. HIST2 has not been started.

## Division coverage and mapping

All mappings have explicit provider-ID/country/name evidence; source date coverage below precedes exclusions. Full season-to-internal-ID mappings are in the local season audit.

| Country / division | API league / internal tournament | Provider competition | Source dates | Source rows | Accepted |
|---|---|---|---|---:|---:|
| Argentina / ARG | 128 / 47 | Liga Profesional Argentina | 2012-08-03–2026-09-08 | 6,355 | 2,667 |
| Austria / AUT | 218 / 270 | Bundesliga | 2012-07-21–2026-09-02 | 2,668 | 351 |
| Belgium / B1 | 144 / 226 | Jupiler Pro League | 1995-08-04–2026-09-06 | 8,750 | 1,139 |
| Brazil / BRA | 71 / 362 | Serie A | 2012-05-19–2026-09-08 | 5,576 | 2,757 |
| China / CHN | 169 / 86 | Super League | 2014-03-07–2026-09-06 | 3,013 | 333 |
| Germany / D1 | 78 / 212 | Bundesliga | 1993-08-07–2026-09-06 | 10,116 | 119 |
| Germany / D2 | 79 / 142 | 2. Bundesliga | 1993-07-28–2026-09-06 | 10,208 | 122 |
| Denmark / DNK | 119 / 382 | Superliga | 2012-07-13–2026-09-07 | 2,994 | 1,692 |
| England / E0 | 39 / 40 | Premier League | 1993-08-14–2026-09-06 | 12,734 | 5,580 |
| England / E1 | 40 / 153 | Championship | 1993-08-14–2026-09-09 | 18,285 | 6,709 |
| England / E2 | 41 / 155 | League One | 1993-08-14–2026-09-10 | 18,124 | 5,127 |
| England / E3 | 42 / 154 | League Two | 1993-08-14–2026-09-05 | 17,984 | 4,470 |
| England / EC | 43 / 416 | National League | 2005-08-13–2026-09-05 | 11,306 | 3,333 |
| France / F1 | 61 / 294 | Ligue 1 | 1993-07-23–2026-09-06 | 11,874 | 3,788 |
| France / F2 | 62 / 160 | Ligue 2 | 1996-08-10–2026-09-07 | 11,360 | 3,621 |
| Finland / FIN | 244 / 420 | Veikkausliiga | 2012-04-15–2026-09-09 | 2,682 | 1,272 |
| Greece / G1 | 197 / 323 | Super League 1 | 1994-09-24–2026-09-10 | 8,160 | 1,276 |
| Italy / I1 | 135 / 319 | Serie A | 1993-08-29–2026-09-07 | 11,756 | 4,237 |
| Italy / I2 | 136 / 328 | Serie B | 1997-08-31–2026-09-07 | 12,332 | 3,753 |
| Ireland / IRL | 357 / 398 | Premier Division | 2012-03-02–2026-09-04 | 2,707 | 672 |
| Japan / JPN | 98 / 88 | J1 League | 2012-03-10–2026-09-06 | 4,583 | 2,531 |
| Mexico / MEX | 262 / 50 | Liga MX | 2012-07-21–2026-09-07 | 4,714 | 1,409 |
| Netherlands / N1 | 88 / 256 | Eredivisie | 1993-08-14–2026-09-09 | 10,068 | 2,947 |
| Norway / NOR | 103 / 387 | Eliteserien | 2012-03-23–2026-09-06 | 3,534 | 1,683 |
| Portugal / P1 | 94 / 260 | Primeira Liga | 1994-08-20–2026-09-10 | 9,308 | 2,355 |
| Poland / POL | 106 / 117 | Ekstraklasa | 2012-08-17–2026-09-07 | 4,140 | 889 |
| Romania / ROU | 283 / 190 | Liga I | 2012-07-20–2026-09-07 | 4,245 | 506 |
| Russia / RUS | 235 / 161 | Premier League | 2012-07-20–2026-08-02 | 3,416 | 825 |
| Scotland / SC0 | 179 / 222 | Premiership | 1994-08-13–2026-09-09 | 6,992 | 2,151 |
| Scotland / SC1 | 180 / 223 | Championship | 1994-08-13–2026-09-05 | 5,697 | 805 |
| Scotland / SC2 | 183 / 224 | League One | 1997-08-05–2026-09-05 | 5,138 | 706 |
| Scotland / SC3 | 184 / 225 | League Two | 1997-08-05–2026-09-05 | 5,137 | 650 |
| Spain / SP1 | 140 / 2 | LaLiga | 1993-09-05–2026-09-07 | 12,745 | 2,139 |
| Spain / SP2 | 141 / 271 | Segunda División | 1996-08-31–2026-09-07 | 13,822 | 2,632 |
| Sweden / SWE | 113 / 184 | Allsvenskan | 2012-03-31–2026-09-07 | 3,543 | 87 |
| Switzerland / SWZ | 207 / 304 | Super League | 2012-07-13–2026-09-06 | 2,714 | 24 |
| Turkey / T1 | 203 / 307 | Süper Lig | 1994-08-13–2026-09-07 | 10,129 | 2,324 |
| USA / USA | 253 / 357 | Major League Soccer | 2012-03-10–2026-09-10 | 6,173 | 3,224 |

## Local artifacts and hashes

Raw source root: `research/sources/football_data/` (CSV, original Notes/HTML, discovery and per-file metadata). Both this tree and `research/output/` remain gitignored.

Identity freeze: `research/output/hist1/identities.jsonl` and `identities.metadata.json`. Original pilot and the first full build remain preserved. Final normalized/matched freeze: `research/output/hist1/full_20260913_final/`.

| Final artifact | Purpose | SHA-256 |
|---|---|---|
| `cohort.jsonl.gz` | Accepted historical identities with separate market observations and quality flags | `1b01d30a83bd58a6256a2eb4d9c1e6da7bfbacca65066ea754500b86ed481424` |
| `inventory.json` | Files, headers, interpreted markets, results/stats and source schemas | `6bdf3a3efc479ea574f384cf08b4db04050739992010ee29946989bf96395dc7` |
| `manifest.json` | Automated build evidence; pending manual review state | `19e09fc2692653856152baef141c094d6d8780eafcd921c3576e7049712b4013` |
| `market_inventory_by_file.json` | All-source per-file market/timing/prefix availability | `6457811b41da274d1963463059d1eb42bb064e9f1dada4f2dac95c4c6c02a51d` |
| `matching_audit.jsonl.gz` | Every source record with accepted/rejected identity evidence | `4dde65a7023267a7c222dd6503f5f5d4b2d738f82dbef8cd15adcbbbc2767800` |
| `matching_by_team.json` | Matching classes and rates per source team | `cd1ae7386a654737d53663b94a1bfa64641b5aa13cb3454037b80ef1561fe804` |
| `review.json` | Hash-bound final review decision | `18bc2611e65ed08eb51ba7da1f09d49bf6e41c69c01db8d2a5411bdc9be6ba99` |
| `review_samples.json` | Inspectable local original/provider sample evidence | `cacbf9eb797dec2da25fbbdb37d64b2ea33efcf532995f1e3ce71f5f388bea1b` |
| `season_mapping_audit.json` | Accepted source seasons to internal season IDs | `d3d1c17020f0eea6d0edbcae1424466d3d80892956dab6cb7340a5c82755d583` |
| `supplemental_checks.json` | Full accepted-row invariants and union coverage | `305ee6853dba68c5e79d61cf5e2eabd38a42d01209e3f28d4ebf57f117789d9e` |

Source inventory content SHA-256: `90cf7987d9fb187dc64df8a2a2922db7475b2c5b0cb4540b3456a1c000f8f6cb`.
Final research implementation SHA-256: `a97613093cbaf1d2f6b0a17895718f581e6627a7c1ba3b08c91afecaa8d8d4a9`.
Implementation hashing concatenates package files in sorted filename order; it excludes generated caches and separately records the Git baseline. The committed source manifest supplies per-CSV byte hashes and schema fingerprints. The committed measurements reference each local artifact by exact path, byte size and SHA-256.
