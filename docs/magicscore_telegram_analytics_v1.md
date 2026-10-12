# Magicscore Telegram analytics v1

The customer bot writes `MagicscoreTelegramUserEvent` rows on a best-effort basis. A failed analytics insert is logged and does not stop the bot response. The control bot only reads subscriber, event, and payment tables; its existing notifier authorization gates every new command.

`/start <source>` accepts a 1–64 character Telegram identifier using letters, digits, `_`, and `-`. Examples: `magicscore_news`, `tg_channel_001`, `forum_001`, `facebook`. An optional `source--campaign` form records both fields. The subscriber's first `/start` fixes acquisition attribution, including an unknown first touch. Later starts may put a different source on that event but never change the subscriber's acquisition fields. Historic subscribers remain `organic/unknown`; no historical events are backfilled.

## Magicscore News channel integration

Required production configuration for the customer bot:

```dotenv
MAGICSCORE_NEWS_CHANNEL_URL=<official channel URL>
MAGICSCORE_BOT_PUBLIC_URL=<public customer bot URL>
```

Both settings default to empty. `MAGICSCORE_NEWS_CHANNEL_URL` enables the `📢 Magicscore News` URL button on `/start` and `/help` when set to an HTTPS `t.me` or `telegram.me` channel URL. Without it, onboarding works normally and the button is omitted. Channel membership is optional and never gates predictions or premium access.

Use the canonical News → Bot link in channel posts: `<MAGICSCORE_BOT_PUBLIC_URL>?start=magicscore_news`, for example `https://t.me/MagicscoreBot?start=magicscore_news`. Set `MAGICSCORE_BOT_PUBLIC_URL` to the customer bot's public `https://t.me/<username>` URL. The `news_to_bot_url()` helper removes a trailing slash, preserves other query parameters, and replaces any existing `start` parameter. A new subscriber arriving through `/start magicscore_news` retains `magicscore_news` as the first-touch acquisition source; returning subscribers keep their original acquisition fields. The source appears in the existing generic `/sources` control-bot report.

First-touch attribution from the channel to the bot is reliable when Telegram passes the deep-link parameter to `/start`. A normal Telegram URL button supplies no reliable click callback, so bot → channel clicks are not directly measurable. Rendering or delivering the button does not record `news_channel_clicked`; that event type remains unused.

`my_chat_member` updates set `is_reachable` and record a block or unblock transition. Existing subscribers start with unknown reachability until a membership update or `/start`. A user choosing `/stop` remains reachable. The statistics exclude subscriber PK 2 and every `is_admin=True` row.

Reports use `DJANGO_TIME_ZONE` (default `Europe/Kyiv`). New users use the local calendar day, inclusive of today, for 7 and 30 day windows. DAU counts unique users with a tracked interaction since local midnight. WAU and MAU use rolling 7 and 30 day windows. Activity interactions are start and upgrade open; the analytics model also recognizes prediction and news click event types, but the current customer bot does not emit those events. Payment and membership state changes do not count as activity.

The first funnel reports unique event totals since tracking began. It shows N/A for `onboarding_completed` and `predictions_opened` because neither flow exists in the Telegram bot. The available stages are not an ordered cohort. Historic counts are never inferred. `/stats` uses a reliable ever-paid conversion from payment records and shows start-to-prediction conversion as N/A. PLUS trial/promo means finite active PLUS access with no payment record; the schema cannot distinguish historical trials from manual promotional access.

Currently instrumented events: `bot_started`, `upgrade_opened`, `trial_started`, `subscription_started`, `subscription_cancelled`, `subscription_expired` when a Telegram expired subscription update arrives, `bot_blocked`, and `bot_unblocked`. `news_channel_clicked` is reserved but unused because a normal URL button cannot establish a click. No separate onboarding completion, prediction list open, or individual prediction open interaction exists. Automatic expiry of a time-limited grant has no existing transition worker, so it is visible in plan state but produces no `subscription_expired` event. Events are not backfilled.

## v1.1 reachability and Telegram Sent audit

`is_reachable=True` now follows a private inbound message or callback, a successful customer-bot response, or a successful prediction/result send. `False` follows a private `my_chat_member` kick or Telegram's explicit 403 response for a blocked or deactivated user. Timeouts, network failures, and Telegram server errors leave the last known state unchanged. The state helper writes only on a transition and records `bot_blocked` on becoming unreachable and `bot_unblocked` on recovering from a known unreachable state. Persistence of this analytics state is best effort. Old users with no reliable observation stay unknown; there is no reachability backfill. A `/stop` is still a reachable interaction.

`/audit_telegram` reads successful prediction deliveries for customers only. Subscriber PK 2 and `is_admin=True` are excluded. A delivery is one prediction sent to one recipient; a unique prediction is one snapshot, regardless of recipients. Result delivery coverage is **per recipient delivery**: settled, valid-outcome deliveries eligible under the current result-send policy (or already sent) form the denominator. Pending predictions, voids, and invalid settlements are separate. When the notifier enforces a qualified-feed rollout boundary, historical non-Official deliveries it deliberately skips are also separate. The report never sends or repairs a result.

Result message IDs and Telegram-confirmed `reply_to_message` IDs are persisted prospectively. A stored prediction message ID alone does not prove that the result was a reply. Historical result rows without reply metadata show as unconfirmed/N/A. A confirmed mismatched reply reference is counted separately. Telegram may omit reply metadata from a successful response, so those sends remain unconfirmed rather than being guessed.

Confidence buckets use the immutable V091 `MagicscorePredictionSnapshot.confidence`: `<0.50`, `0.50–<0.60`, `0.60–<0.65`, `0.65–<0.70`, `0.70–<0.745`, `0.745–<0.80`, and `>=0.80`. Buckets and overall accuracy count each delivered snapshot once. Hit rate uses settled wins and losses only. The Telegram Sent odds source is `MagicscoreTelegramDelivery.predicted_outcome_odds_at_send`, captured after a successful customer send from the latest usable pre-match median Match Winner consensus for the predicted outcome (or from the price already selected by the qualified feed). For a unique prediction with several recipients, the earliest successful customer delivery supplies the one flat 1.00 unit stake and price. If that delivery has no valid send-time odds, odds, profit, and ROI for that prediction are N/A; later prices do not replace it. Pending, void, and invalid predictions are excluded from ROI. A win earns `odds - 1`, a loss loses `1`; ROI divides total profit by the number of settled unique predictions with valid odds. Historical deliveries lack send-time odds and are not reconstructed from later market data or Official Pick prices.

`plan_at_send` stores the effective FREE/PLUS/PRO access when Telegram confirms a prediction send. `access_at_send` additionally identifies finite unpaid PLUS trial/promo access, matching the existing plan reporting distinction. Historical NULLs remain N/A and are not inferred from today's subscriber plan. Admin deliveries are omitted from these product totals. The notifier does not yet durably record every entitlement skip, duplicate, or transient failed attempt, so failed/skipped counts remain N/A; adding an attempt ledger would require a broader send-pipeline change.
