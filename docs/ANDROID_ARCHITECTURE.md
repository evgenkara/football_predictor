# Magicscore Android Architecture

## FP-014 scope

FP-014 replaces the canonical-ID detail placeholder with the first native
Magicscore Match Detail screen. The existing daily Match Center remains the
entry point. Detail loads the canonical match, normalized statistics, and the
current officially published Magicscore prediction through three read-only
`/api/v1/` resources. Polling, persistence, provider access, prediction
execution, odds, and betting decisions remain outside Android.

## Technology

Magicscore Android uses Kotlin, Jetpack Compose, Material 3, Navigation Compose,
Retrofit, and kotlinx.serialization. The project remains on JDK 17, minimum SDK
26, target SDK 36, compile SDK 37, AGP 9.3.2, Gradle 9.5.0, and Kotlin/Compose
compiler 2.3.21. FP-013 adds Retrofit 3.0.0, its Kotlin serialization converter,
kotlinx.serialization JSON 1.11.0, and Lifecycle Compose ViewModel 2.10.0. It
does not introduce a dependency-injection framework, database, image loader, or
second HTTP stack.

## Client boundary and data flow

```text
Compose Match Center
        ↓
MatchesViewModel
        ↓
MatchesRepository
        ↓
MagicscoreApi
        ↓
Retrofit + kotlinx.serialization
        ↓
/api/v1/
        ↓
backend application and domain layers
```

Retrofit DTOs exactly represent the public health, paginated match, team,
tournament, season, and nullable score contracts. They are mapped into small
provider-neutral Kotlin models before reaching UI state. Unknown additive JSON
fields are ignored, explicit nulls remain explicit, and unknown future status
strings map to the internal `Unknown` fallback rather than failing composition.
Malformed required data becomes a controlled repository failure.

Android never connects to PostgreSQL and never contacts API-Football,
SofaScore, OddsPapi, Telegram, a collector, or a prediction engine. It contains
no provider URL, identifier, key, token, raw payload, or database credential.

## Dependency construction

`AppContainer` is the small manual construction boundary. It creates the
intentionally configured `Json`, one Retrofit instance, one `MagicscoreApi`,
`NetworkMatchesRepository`, and `NetworkMatchDetailRepository`. `MainActivity`
passes both repositories into the Compose application. ViewModel factories make
the dependencies replaceable in JVM tests. There is no mutable service locator,
DI framework, or second HTTP client.

## API configuration and network policy

`ApiConfig` remains the only base-URL boundary and requires an absolute URL
ending exactly at `/api/v1/`, with no credentials, query, or fragment. Endpoint
annotations therefore use relative `health/` and `matches/` paths and do not
repeat the version prefix.

Debug defaults to `http://10.0.2.2:8000/api/v1/`, the Android emulator mapping
to the developer host. Only the debug manifest installs a network-security
configuration, and its sole cleartext exception is exactly `10.0.2.2`.
Release reads `MAGICSCORE_API_BASE_URL`, requires HTTPS, and fails
deterministically when unset or invalid. No production hostname is invented.

The main manifest adds only `android.permission.INTERNET`. Cleartext is not
enabled in the main or release manifest, and no credential or provider key is
placed in Android configuration.

## Health behavior

Match Center startup launches one lightweight `GET health/` request. Only a
decoded response whose `status` is exactly `ok` is Online; an unexpected
contract or request failure is Offline. There is no polling. Health and match
loads run independently, so either can succeed while the other fails and
matches are never gated on the status indicator.

## Daily Match Center and pagination

The initial selected day is `LocalDate.now(ZoneOffset.UTC)`. Previous, Today,
and next use `minusDays(1)` and `plusDays(1)`. This selected date is an API UTC
calendar day and is sent as ISO `YYYY-MM-DD`, matching the Web and backend
contract.

The repository requests `page_size=100`, obtains the first response count,
derives subsequent page numbers locally, and requests only the known relative
`matches/` endpoint. It never follows `next` URLs. Page counts, page sizes,
stable counts, non-empty continuation pages, final result size, and a fixed
maximum page guard protect against malformed metadata and unbounded loops.
The repository returns the complete selected day or a controlled failure.

The ViewModel exposes immutable Loading, Ready, Empty, and Error content state
while retaining date controls in every state. Retry reloads the selected date.
Each date load cancels its predecessor, uses `viewModelScope`, and captures a
monotonic request generation plus selected date. A cancelled request that still
completes cannot overwrite newer state.

## Time, grouping, and cards

Selected API date and kickoff display deliberately use different semantics:

- selected Match Center date: UTC calendar day;
- displayed kickoff: timezone-aware backend instant converted by `java.time`
  into the device's current local timezone.

Matches group from the nested canonical tournament summary; there are no
tournament lookups. Matches sort by kickoff then canonical match ID. Groups
sort by their earliest kickoff and then tournament ID for deterministic ties.
Headers show tournament name and a present country code.

Reusable Compose match cards show team names, textual canonical status, local
kickoff for scheduled matches (or a canonical state label), and only complete
non-scheduled scores. Null or incomplete scores are never rendered as `0:0` or
otherwise invented. Cards have merged descriptive click semantics and navigate
through `match/{canonical_match_id}`. The ID is the navigation identity boundary;
no match object or provider identifier is passed through navigation.

The Match Center performs only one health request and the necessary daily
`matches/` pages. It makes no per-match, statistics, prediction, tournament,
logo, odds, or live-refresh requests, preventing N+1 behavior.

## Match detail data flow

```text
Compose MatchDetailScreen
        ↓
MatchDetailViewModel (SavedStateHandle canonical ID)
        ↓
MatchDetailRepository
        ↓
shared MagicscoreApi / Retrofit
        ↓
/api/v1/matches/{id}/
/api/v1/matches/{id}/statistics/
/api/v1/matches/{id}/predictions/
```

The route value is parsed as a positive `Long`. Invalid values produce a
controlled Back-only UI and make no request. The primary canonical match loads
first. HTTP 404 becomes the dedicated “Match not found” state and prevents both
secondary requests. Connectivity, server, and malformed primary failures become
a retryable “Unable to load match” state.

After primary success, the header renders immediately and statistics and
prediction loads start concurrently under supervised structured coroutines.
Each section has independent Loading, Available, Unavailable, and Error states.
A section failure or retry cannot conceal the header or overwrite the other
section. Primary and section requests use cancellation plus monotonic generation
guards so stale completions cannot overwrite newer state.

A normal successful detail open makes one match request, one statistics request,
and one prediction request. It makes no team, tournament, per-statistic,
per-market, or provider requests. The global health request remains independent
and may already have been initiated by Match Center state.

## Statistics contract and presentation

The statistics DTO follows the public response exactly: canonical `match_id`,
`available`, and nullable `statistics`. Available statistics contain only the
public expected-goals, shots, possession, corners, offsides, fouls, cards,
goalkeeping, and passing groups. `available=false` with `statistics=null` is a
successful unavailable result, not a request error.

Every numeric statistic remains nullable through DTO, domain, and ViewModel
state. Compose displays null as an em dash and never changes it to zero. Counts,
decimals, and already-normalized percent values receive presentation formatting
only. The responsive stacked page uses a numeric Home / Metric / Away table
without horizontal scrolling or a chart dependency.

## Official prediction contract and presentation

The prediction DTO follows the public response exactly: canonical `match_id`,
`available`, optional public `generated_at`, and nullable `prediction` containing
`predictions.v1` markets. The domain maps only the provider-neutral public
`match_result`, `total_goals`, `both_teams_to_score`, and `team_totals`
namespaces. Optional namespaces remain optional, line keys remain canonical
decimal strings such as `"2.5"`, and Android renders only members supplied by
the response. Unknown additive JSON fields are ignored.

Probabilities stay as decimal `0.0..1.0` values in DTO and domain models.
Compose converts them to localized percentage text only when rendering; it does
not normalize groups, invent complements, or label the largest probability as
confidence. The API contract has no confidence value. Public `generated_at` is
shown subtly in the device timezone. Internal model, artifact, feature,
training, publication, and provider metadata do not exist in the Android domain.

Android only reads an already persisted, officially published Magicscore
prediction. Detail GET requests never run Poisson, Elo, Dixon-Coles, ML,
ensemble, or calibration code and never fall back to API-Football predictions or
betting records. Android contains no provider endpoint or credential.

## Adaptive UI and accessibility

The FP-012 top bar, bottom navigation, theme, insets, and centered 960 dp maximum
content width are preserved. The scrollable screen has touch-sized labeled date
controls, textual loading/empty/error states, Retry, long-name ellipsis, status
text in addition to color, descriptive backend status, and useful card click
semantics. Normal cards do not scroll horizontally.

Match Detail uses the same centered maximum width in a phone-first vertical
list. Long team and market labels wrap or ellipsize within weighted columns.
Back is a labeled touch target; headings are semantic; status, statistics, and
probabilities have visible text rather than color-only meaning; and statistic
rows expose Home / metric / Away descriptions to accessibility services.

## Tests

JVM tests cover DTO mapping, nullable scores, unknown status fallback, public
field neutrality, UTC Today, calendar arithmetic, deterministic grouping,
local kickoff formatting, one-page and multi-page pagination, full collection,
the 100-row request size, malformed pagination guards, health contract, all
ViewModel content states, Retry, date navigation, independent health failure,
and stale-request protection without live networking. Repository tests use a
fake `MagicscoreApi`; ViewModel tests use a fake repository and coroutine test
schedulers. FP-014 adds deterministic DTO/domain coverage for nullable
statistics, unavailable responses, partial markets, decimal probabilities,
additive JSON fields, and absence of private/provider metadata. Fake repository
tests verify primary-first loading, no secondaries after not found, immediate
header readiness, independent secondary completion, retry isolation, invalid
routes, and stale primary protection without sleeps. Compose instrumentation
source checks the application shell plus Match Detail, teams, Statistics,
Magicscore Prediction, and Back control without requiring an emulator during
compilation.
