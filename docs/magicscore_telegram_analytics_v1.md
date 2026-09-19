# Magicscore Telegram analytics v1

The customer bot writes `MagicscoreTelegramUserEvent` rows on a best-effort basis. A failed analytics insert is logged and does not stop the bot response. The control bot only reads subscriber, event, and payment tables; its existing notifier authorization gates every new command.

`/start <source>` accepts a 1–64 character Telegram identifier using letters, digits, `_`, and `-`. Examples: `magicscore_news`, `tg_channel_001`, `forum_001`, `facebook`. An optional `source--campaign` form records both fields. The subscriber's first `/start` fixes acquisition attribution, including an unknown first touch. Later starts may put a different source on that event but never change the subscriber's acquisition fields. Historic subscribers remain `organic/unknown`; no historical events are backfilled.

The news button appears on `/start` and `/help` when `MAGICSCORE_NEWS_CHANNEL_URL` is set to an HTTPS `t.me` or `telegram.me` URL. Its callback records `news_channel_clicked` and sends the link. It does not gate predictions or request a channel membership check.

`my_chat_member` updates set `is_reachable` and record a block or unblock transition. Existing subscribers start with unknown reachability until a membership update or `/start`. A user choosing `/stop` remains reachable. The statistics exclude subscriber PK 2 and every `is_admin=True` row.

Reports use `DJANGO_TIME_ZONE` (default `Europe/Kyiv`). New users use the local calendar day, inclusive of today, for 7 and 30 day windows. DAU counts unique users with a tracked interaction since local midnight. WAU and MAU use rolling 7 and 30 day windows. Activity interactions are start, prediction open, individual prediction open, upgrade open, and news click. Payment and membership state changes do not count as activity.

The first funnel reports unique event totals since tracking began. It shows N/A for `onboarding_completed` and `predictions_opened` because neither flow exists in the Telegram bot. The available stages are not an ordered cohort. Historic counts are never inferred. `/stats` uses a reliable ever-paid conversion from payment records and shows start-to-prediction conversion as N/A. PLUS trial/promo means finite active PLUS access with no payment record; the schema cannot distinguish historical trials from manual promotional access.

Currently instrumented events: `bot_started`, `upgrade_opened`, `trial_started`, `subscription_started`, `subscription_cancelled`, `subscription_expired` when a Telegram expired subscription update arrives, `bot_blocked`, `bot_unblocked`, and `news_channel_clicked`. No separate onboarding completion, prediction list open, or individual prediction open interaction exists. Automatic expiry of a time-limited grant has no existing transition worker, so it is visible in plan state but produces no `subscription_expired` event. Events are not backfilled.
