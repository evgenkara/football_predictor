# Magicscore Android Architecture

## FP-013 scope

FP-013 turns the native FP-012 foundation into the first functional Android
Magicscore client. It provides backend health and a paginated daily Match
Center. Match cards establish canonical-ID navigation to an honest FP-014
placeholder; match detail, statistics, predictions, polling, persistence, and
provider access are not part of this stage.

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
intentionally configured `Json`, Retrofit, `MagicscoreApi`, and
`NetworkMatchesRepository`. `MainActivity` passes the repository into the
Compose application, and `MatchesViewModel.Factory` makes that dependency
replaceable in JVM tests. There is no mutable service locator or DI framework.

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
through `match/{canonical_match_id}`. The registered destination only displays
the canonical ID and “Coming in FP-014”; it makes no detail request.

The Match Center performs only one health request and the necessary daily
`matches/` pages. It makes no per-match, statistics, prediction, tournament,
logo, odds, or live-refresh requests, preventing N+1 behavior.

## Adaptive UI and accessibility

The FP-012 top bar, bottom navigation, theme, insets, and centered 960 dp maximum
content width are preserved. The scrollable screen has touch-sized labeled date
controls, textual loading/empty/error states, Retry, long-name ellipsis, status
text in addition to color, descriptive backend status, and useful card click
semantics. Normal cards do not scroll horizontally.

## Tests

JVM tests cover DTO mapping, nullable scores, unknown status fallback, public
field neutrality, UTC Today, calendar arithmetic, deterministic grouping,
local kickoff formatting, one-page and multi-page pagination, full collection,
the 100-row request size, malformed pagination guards, health contract, all
ViewModel content states, Retry, date navigation, independent health failure,
and stale-request protection without live networking. Repository tests use a
fake `MagicscoreApi`; ViewModel tests use a fake repository and coroutine test
schedulers. The Compose instrumentation source checks the application title,
Match Center, and Today control without requiring an emulator during build.
