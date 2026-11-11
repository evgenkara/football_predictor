# Android 1.0 release checklist

## Automated gate

- [ ] `./gradlew testDebugUnitTest`
- [ ] `./gradlew lintRelease`
- [ ] `./gradlew bundleRelease`
- [ ] Inspect `app/build/outputs/bundle/release/app-release.aab` and record SHA-256.
- [ ] Confirm `applicationId=com.magicscore.app`, `versionCode=10000`, `versionName=1.0.0`, target SDK and min SDK in the built manifest.
- [ ] Confirm release traffic is HTTPS-only and base URL is `https://magicscore.pro/api/v1/`.
- [ ] Confirm merged permissions contain only expected `android.permission.INTERNET` and user-initiated `android.permission.POST_NOTIFICATIONS`.
- [ ] Run tests on a small phone, large phone and tablet/API 26+; verify rotation and system font scaling.
- [ ] Smoke-test UK/RU/EN, offline/error states, empty data, LIVE refresh, local favorites, search, team/player/competition navigation, local match reminders and locked prediction access.
- [ ] Verify adaptive, round and themed monochrome launcher icons on Pixel 7 Pro; confirm M/S safe-zone and no clipping.

## Signing

Signing secrets are never stored in Git. CI/release environment must provide:

- `MAGICSCORE_ANDROID_KEYSTORE`
- `MAGICSCORE_ANDROID_STORE_PASSWORD`
- `MAGICSCORE_ANDROID_KEY_ALIAS`
- `MAGICSCORE_ANDROID_KEY_PASSWORD`

Use a protected upload key, store it outside the repository and back it up securely. Prefer Play App Signing. An unsigned local AAB is a build verification artifact only, not upload-ready.

## Play Console manual work

- [ ] Create/verify the app entry for `com.magicscore.app` and enroll in Play App Signing.
- [ ] Upload 512×512 icon, 1024×500 feature graphic and localized screenshots.
- [ ] Paste localized listing from `PLAY_STORE.md` and verify character limits.
- [ ] Complete Data safety, content rating, target audience, ads declaration and app access forms.
- [ ] Verify privacy policy URL `https://magicscore.pro/privacy/` and support email.
- [ ] Upload the signed AAB to Internal testing first; review pre-launch report and device catalog warnings.
- [ ] Complete closed/open testing requirements applicable to the developer account.
- [ ] Promote only after owner approval. Do not change production backend or publish from this PR.
