# Android 1.0 build verification — 2026-11-07

Source branch: `feat/android-free-v1`

Base: `origin/main` at `7e9a4571ac901732605139cfa5f5aa7a4774f93d`

## Verified gates

- `./gradlew testDebugUnitTest` — PASS.
- `./gradlew lintRelease` — PASS, 0 errors and 1 informational warning (newer Gradle available).
- `./gradlew bundleRelease` — PASS with R8/resource shrinking.
- Merged release manifest: `com.magicscore.app`, version `10000` / `1.0.0`, minSdk 26, targetSdk 37, cleartext disabled.
- Permissions: `INTERNET` plus AndroidX's app-signature-scoped dynamic receiver permission; no location, contacts, storage, camera, microphone, billing or advertising permission.
- Public API smoke: `/api/v1/home/` schema v1 and `/api/v1/matches/{id}/` nested `match/sections/access` returned successfully over HTTPS. The client canonicalizes Android's legacy `Europe/Kiev` alias to `Europe/Kyiv`, which the current VPS accepts.

## AAB status

Path (local, ignored build output): `app/build/outputs/bundle/release/app-release.aab`

Size: approximately 3.6 MB

SHA-256: `a52833a551280f565b7607c7ea40879f63f89d7b4536f03000849da09bf5e6d7`.

The local bundle is intentionally **unsigned** because no signing secrets were supplied. It proves release compilation/minification, but it is not upload-ready. Produce the Play upload artifact with the four protected `MAGICSCORE_ANDROID_*` environment variables documented in `RELEASE_CHECKLIST.md`; never commit the keystore or passwords.

## Not performed

- Device smoke not completed: emulator could not boot. Physical-device testing and screenshots remain required.
- No Play Console upload or publication was performed.
- No VPS, backend, collector, database, provider quota or model pipeline was changed.

## Android UI revision (PR #249; 2026-11-07)

The Gradle gates and AAB SHA-256 above belong to the **previous** implementation,
not to the new compact Calendar/LIVE and Match Center code. They are retained
only as historical build evidence and **must not be used for Play upload**.

Changed in the UI revision: club/league logos with Coil networking, compact
match rows, selectable week, balanced match header, readable H2H, responsive
statistics and standings, UK/RU/EN labels, nullable standings W/D/L fields.

Required one-time verification on Linux Mint:
`./gradlew --no-daemon testDebugUnitTest lintRelease bundleRelease assembleDebug -PMAGICSCORE_DEBUG_API_BASE_URL=https://magicscore.pro/api/v1/`

Verify on Pixel 7 Pro: non-empty logos, long club names, calendar date selection,
LIVE, H2H status alignment, two-line statistics labels, and missing standings
values displayed as dashes. Record new AAB SHA after a successful build.
No signed release or production deployment is claimed.

## UI improvement after Pixel 7 Pro feedback (2026-11-08)

The previous AAB checksum and Gradle PASS are for Android v3 and do not
certify this subsequent code revision. No Play-upload-ready bundle is claimed.

Changes are Android-only: fallback mapping for the six pinned competitions
when production does not yet send api_football_id, persistent star selection
for any other canonical tournament, Today counters, team-tagged event cards,
single horizontal two-club lineup pitch, and structured player biography,
season records, career, transfers and injuries.

Server requirement remains: the API serializer added in Android v3 must be
deployed separately before production /home/ can expose status_minute.
Do not invent elapsed minutes from fixture kickoff or the last event.

One acceptance gate on Linux Mint:
./gradlew --no-daemon testDebugUnitTest lintRelease bundleRelease assembleDebug \
  -PMAGICSCORE_DEBUG_API_BASE_URL=https://magicscore.pro/api/v1/

Then install debug APK on Pixel 7 Pro and check:
six default leagues first on available dates, all league stars, counters,
team/event attribution, both clubs on one pitch, and all player tabs.
Only after passing, recalculate the new AAB SHA-256.


## Android v5 final gate — 2026-11-11T13:51:23Z

- Source: isolated Codex worktree, with no production or primary main checkout changes.
- Django: migration consistency and api.test_product_api_v1 PASS (local test DB).
- Android: testDebugUnitTest, lintRelease, bundleRelease, assembleDebug PASS.
- Unsigned release AAB: `android/app/build/outputs/bundle/release/app-release.aab`
- AAB bytes: 6265349
- AAB SHA-256: `52f0dffdd68352500212df25503a4161b42ea478ddc44bad41cd69e5ef9d374c`
- Physical Pixel 7 Pro visual smoke: pending (APK install alone is not a device smoke).
- New API endpoints/fields require a separately reviewed production deployment.
- Play signing/upload: pending.
