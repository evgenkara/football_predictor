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

SHA-256: `0d83d2b3df152c943e51182890e4b10cb48fbb9331f718ac94e6e146ee66d1cd`.

The local bundle is intentionally **unsigned** because no signing secrets were supplied. It proves release compilation/minification, but it is not upload-ready. Produce the Play upload artifact with the four protected `MAGICSCORE_ANDROID_*` environment variables documented in `RELEASE_CHECKLIST.md`; never commit the keystore or passwords.

## Not performed

- No emulator/device was available, so visual/device smoke and screenshots remain manual.
- No Play Console upload or publication was performed.
- No VPS, backend, collector, database, provider quota or model pipeline was changed.
