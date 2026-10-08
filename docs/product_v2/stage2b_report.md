# Stage 2b implementation report

Date: 2026-10-08

Status: implemented and regression-tested; not deployed.

## Confirmed defects and root causes

| Area | Confirmed defect | Root cause |
| --- | --- | --- |
| Match lineups | Two independent vertical pitches did not communicate the opposing formations. | Each provider lineup was rendered as a self-contained card instead of being transformed into shared pitch coordinates. |
| Player media | Available fixture-player photos were ignored. | The lineup builder read `lineups` but did not join the stored `players` payload. |
| Match events | Rows were too tall and icons lacked a consistent visual state. | Several legacy CSS passes imposed large minimum heights; event type was not exposed as a styling class. |
| Date navigation | Weekday, date, month and today state had weak hierarchy and awkward mobile composition. | The item used a flat three-part grid and replaced today's weekday with a different label. |
| Team squad | The `Состав` tab was disabled. | No service aggregated the already stored lineup/player observations for a canonical team and season. |
| Standings | 47 of 512 tournament/season pairs around the active product window had no stored `TournamentStandings` row despite complete provider mappings. | Standings ingestion is asynchronous and had not materialized every pair; the view had no safe fallback. |
| Cups | Cup matches showed a generic unavailable-table state. | The match service had no knockout-round model derived from canonical fixtures. |
| Logos | A missing `ExternalTeamId` always forced a placeholder even when a trusted raw API-Football identity was present. | Media resolution only consulted normalized mapping rows. |
| Pitch positioning | Locale-aware float rendering produced values such as `26,0%`, invalidating CSS coordinates in Russian/Ukrainian locales. | Tactical and statistic percentages were not passed through Django's `unlocalize` filter. |

## Implemented

### Match lineups and events

- Replaced the two main vertical pitches with one horizontal shared pitch.
- Home formation is mapped from its own goal on the left; away formation is mirrored from the right.
- Only provider `grid` coordinates are placed on the pitch. Missing coordinates are not inferred.
- Kept two readable player-list columns below the pitch with starters, substitutes, numbers, positions, coach and substitution history.
- Joined trusted API-Sports player photos from stored fixture-player payloads, with initial placeholders on missing/broken images.
- Added event-type classes and compact desktop/mobile row sizing for goals, cards, substitutions and VAR.

Primary files:

- `web/services/match_center.py`
- `web/templates/web/match_detail.html`
- `web/templates/web/includes/match_lineup.html`
- `web/static/web/match-center.css`

### Homepage calendar

- Retained the fixed today −3 through today +3 range.
- Reworked each item into weekday, date/month and a separate today indicator.
- Kept timezone and tournament parameters through navigation.
- Desktop uses seven stable columns; mobile uses a scrollable, snap-aligned strip without forced line breaks.

Primary files:

- `web/views.py`
- `web/templates/web/home.html`
- `web/static/web/home-product2.css`

### Team Center

- Upcoming fixtures remain unlimited, chronologically ascending and driven by canonical home/away foreign keys.
- Match links and canonical IDs are emitted in rendered markup for integrity checks.
- Activated `?tab=lineups` without changing the indexed team URL.
- Squad content is aggregated from all stored lineup/player observations in the reference season, not from invented roster data.
- Added positions, shirt numbers, photos and last-observed starter/substitute status.

Primary files:

- `web/services/team_center.py`
- `web/team_views.py`
- `web/templates/web/team_detail.html`
- `web/static/web/magicscore-premium.css`

### Standings and cups

- Provider standings remain authoritative when present, including group selection containing the match teams.
- When provider standings are missing, a table is calculated only for competitions marked as standings-capable, or for a named group stage, and only from finished canonical matches with final scores.
- Calculated tables are explicitly labelled “По сыгранным матчам”; knockout rounds are excluded.
- Cups now render a horizontally scrollable bracket from real provider round names and canonical fixtures.
- Two-leg pairings are grouped by team pair and aggregate scores are calculated only when every stored leg has a score.
- Penalty scores and links to every stored leg are displayed when available.
- When neither meaningful standings nor sufficient knockout data exists, the section and navigation item are omitted instead of showing a misleading table.

### Logo coverage

- Team and competition media resolution now falls back to trusted numeric identities in canonical `raw_data` when normalized mappings are absent.
- Existing verified local assets and provider URLs remain preferred; no synthetic logos were added.
- Bracket and squad contexts use the same resolver and branded initial fallback behavior.

## Data audit results

- Active standings window: 512 tournament/season pairs.
  - 465 had stored provider tables.
  - 22 missing league tables had enough completed canonical results for the safe calculated fallback.
  - 10 league seasons had no completed results and remain intentionally empty.
  - 15 were cup-format competitions and are routed to bracket logic when real knockout rounds exist.
- Real lineup check, match `7322`: 22 positioned players and 22 trusted photos; both formations and eight substitutions were retained.
- Real cup check, tournament `527`: 32 Round-of-64 pairings and four currently stored Round-of-32 pairings rendered from canonical fixtures.
- Real standings fallback check, tournament `316` / season `335`: 18 rows restored from canonical finished matches.
- Real Team Center check, Los Angeles FC: 38 observed squad players, all 38 with number, position and trusted photo; two upcoming fixtures.
- Team identity coverage: 28,035 of 28,441 teams have API-Football mappings. The remaining 406 currently have no recoverable API identity and correctly retain branded placeholders.

## Validation performed

- Focused Stage 2b suite: 44 tests passed.
- Complete `web` and `api` suites: 182 tests passed.
- Prediction product-contract suites: 15 tests passed.
- Django system checks passed.
- Python compilation and `git diff --check` passed.
- Tests cover shared-pitch output, locale-safe coordinates, photos, compact event classes, seven-day/timezone navigation, DST boundaries, team squad tab, non-truncated upcoming fixtures, canonical ordering/home-away ownership/links, calculated standings, knockout aggregation and raw-identity logo fallback.
- Existing SEO/indexed route tests passed; no URL patterns were changed.
- Prediction logic, frozen evaluation and odds pipelines were not modified.

## Blocked or intentionally absent

- Ten current league seasons have no completed canonical results and no stored provider table. No table is shown until source data exists.
- A bracket is not shown if stored fixtures do not contain recognizable knockout rounds.
- Player photos remain partial by design; only trusted API-Sports URLs matching the player ID are accepted.
- 406 teams lack both a canonical API-Football mapping and a recoverable raw identity; a real logo cannot be resolved safely for them.
- No screenshots were available as repository artifacts to compare pixel-for-pixel.
- The browser-control runtime reported no available browser session, so real viewport screenshots and interactive overflow measurements could not be completed. Server-rendered desktop/mobile structure and responsive CSS contracts were validated by tests, but this is not a substitute for final visual QA.

## Deployment readiness recommendation

Do not deploy yet. Functional and data-integrity validation is green, but the release should remain gated on one real-browser pass at representative desktop and mobile widths for the shared pitch, compact event list, calendar strip, Team Center squad, standings table and large cup bracket. No production deployment was attempted.
