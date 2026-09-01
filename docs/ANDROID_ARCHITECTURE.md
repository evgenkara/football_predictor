# Magicscore Android Architecture

## FP-012 scope

FP-012 establishes the native Android application foundation. It does not fetch
matches, render match cards or detail, persist favorites, authenticate users, or
execute predictions. The backend indicator intentionally says `Not connected`.
Real REST integration begins in FP-013.

## Technology

Magicscore Android is a native Android app built with Kotlin, Jetpack Compose,
Material 3, Navigation Compose, and Gradle Kotlin DSL. Native Compose keeps the
client aligned with Android lifecycle, accessibility, window-inset, and adaptive
layout conventions without a WebView or cross-platform runtime.

The project uses JDK 17 language targets and these pinned build versions:

| Setting | Value |
| --- | --- |
| Namespace | `com.magicscore.app` |
| Development application ID | `com.magicscore.app.dev` |
| Debug application ID | `com.magicscore.app.dev.debug` |
| Minimum SDK | 26 |
| Target SDK | 36 |
| Compile SDK | 37 |
| Android Gradle Plugin | 9.3.2 |
| Gradle wrapper | 9.5.0 |
| Kotlin / Compose compiler plugin | 2.3.21 |
| Compose BOM | 2026.08.00 |
| Navigation Compose | 2.10.0 |

Compile SDK 37 is required by the selected current stable Compose line. Target
SDK 36 opts into the current production behavior level and satisfies the
2026 Google Play requirement while Android 17 behavior evaluation remains a
future release-readiness task. Minimum SDK 26 is the deliberate modern baseline
for Magicscore.

The development application ID is not a formally locked Play Store identity.
It must not be treated as final branding or publishing approval.

## Client boundary

```text
Android Compose UI
        ↓
Magicscore API client (FP-013)
        ↓
/api/v1/
        ↓
backend application and domain layers
```

Android never connects to PostgreSQL and never contacts API-Football,
SofaScore, OddsPapi, or Telegram. Provider integration, canonicalization,
normalization, and prediction selection remain backend responsibilities. No
provider URL, key, token, database credential, or prediction engine exists in
the Android project.

## Project structure

```text
android/
├── app/
│   ├── build.gradle.kts
│   └── src/
│       ├── main/
│       │   ├── AndroidManifest.xml
│       │   └── java/com/magicscore/app/
│       │       ├── MainActivity.kt
│       │       ├── data/remote/ApiConfig.kt
│       │       └── ui/
│       │           ├── MagicscoreApp.kt
│       │           ├── components/
│       │           ├── navigation/
│       │           ├── screens/
│       │           └── theme/
│       ├── test/
│       └── androidTest/
├── build.gradle.kts
├── settings.gradle.kts
└── gradle/wrapper/
```

The separation is intentionally small. `ui` owns Compose presentation and
navigation; `data/remote` is only the future Magicscore REST configuration
boundary. FP-012 does not add repositories, use cases, dependency injection,
network clients, persistence, or empty clean-architecture layers.

## Application shell and navigation

`MainActivity` is a `ComponentActivity`, enables modern edge-to-edge rendering,
and renders `MagicscoreApp()` through `setContent`. Material components and
`Scaffold` own safe system-bar insets.

The shell has a title and static backend status in the top app bar, an honest
Match Center foundation state, and bottom destinations for Matches, Favorites,
Predictions, and More. Matches is the only enabled item. The remaining items
are visibly disabled and semantically marked for a future stage.

Navigation Compose starts at `matches`. Stable route concepts exist for
`matches`, `match/{id}`, `favorites`, `predictions`, and `more`. A positive
canonical match-ID route builder is tested, but match detail is deliberately
not registered or implemented in FP-012.

## Theme and adaptive UI

The Compose theme is dark-first and exposes semantic roles for background,
surface, elevated surface, primary and muted text, primary and secondary
accents, success, warning, and error. Typography, rounded shapes, and a compact
spacing scale are centralized. A light palette structure is prepared but no
theme switch is exposed. The values are an implementation baseline, not final
brand approval.

Content uses flexible width and a maximum readable width rather than fixed
phone pixels. The same hierarchy remains usable in compact, large-phone, and
tablet-sized windows. Material controls supply touch targets, labels accompany
icons, status meaning is textual as well as colored, and decorative icon
announcements are suppressed.

## API configuration and network policy

`ApiConfig` validates only a Magicscore `/api/v1/` base URL. It rejects embedded
credentials, queries, fragments, non-API paths, and insecure release URLs.
There is no networking dependency or request execution in FP-012.

Debug builds default to `http://10.0.2.2:8000/api/v1/`, the Android emulator
mapping to the development host. Debug has a network-security configuration
whose cleartext exception is limited to exactly `10.0.2.2`; cleartext is denied
otherwise. This is local development behavior only.

Release builds read `MAGICSCORE_API_BASE_URL` from a Gradle property and default
to an unset value. `ApiConfig` requires the release value to be HTTPS before it
can be used. The repository therefore does not invent or commit a production
domain, and the main/release manifest does not enable cleartext traffic. Base
URLs are configuration, not credentials; credentials must never be placed in
Gradle properties or `BuildConfig`.

## FP-013 direction

FP-013 should add the smallest appropriate HTTP/serialization layer beneath
`data/remote`, consume only the documented Magicscore `/api/v1/` contract, and
introduce explicit loading, empty, failure, and success state for the real Match
Center. It must retain canonical IDs and timezone-aware kickoff values, make no
provider requests, and keep presentation logic out of the backend.
