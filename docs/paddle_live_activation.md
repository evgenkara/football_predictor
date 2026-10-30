# Magicscore PRO — Paddle Live release gate

Status as of 2026-10-30: `magicscore.pro` **in review** at Paddle. Do **not** accept live payments until domain **Approved**, merchant account verified, and legal eligibility separately confirmed.

## Design

- Current Sandbox endpoint remains `POST /billing/paddle/webhook/`.
- Separate Live endpoint: `POST /billing/paddle/live/webhook/`.
- Separate checkout: existing authenticated `GET /account/checkout/`, switched to Live only under explicit gates.
- Separate customer portal: authenticated and CSRF-protected `POST /account/billing/manage/`. Generates a fresh, short-lived Paddle portal session per click; never stores the token/URL in DB.
- Subscriptions and checkout intents carry an explicit `sandbox` / `live` environment. Migration `api.0004` tags existing rows as `sandbox`.
- Only a verified subscription webhook with a server-issued matching-environment intent and an exact configured price can activate PRO; client-side checkout callbacks do not grant access.
- Sandbox always requires DEBUG, Live requires **not** DEBUG. Sandbox and Live price and signing secret cannot be equal.
- Out-of-order events, duplicate event IDs and webhook simulator events cannot give extra access. Canceled/paused/past_due subscriptions do not grant PRO.

## Live environment (VPS only, not GitHub)

Keep **ALL** flags 0 initially. Add credentials securely in `/opt/magicscore/.env` after Paddle verification; never paste keys in a chat/log/commit.

```ini
MAGICSCORE_PADDLE_LIVE_WEBHOOK_ENABLED=0
MAGICSCORE_PADDLE_LIVE_CHECKOUT_ENABLED=0
MAGICSCORE_PADDLE_LIVE_PORTAL_ENABLED=0
MAGICSCORE_PADDLE_LIVE_PRICE_ID=
MAGICSCORE_PADDLE_LIVE_CLIENT_TOKEN=
MAGICSCORE_PADDLE_LIVE_WEBHOOK_SECRET=
MAGICSCORE_PADDLE_LIVE_API_KEY=
```

- `LIVE_PRICE_ID`: **live** recurring USD $6/month price, not the sandbox price.
- `LIVE_CLIENT_TOKEN`: starts with `live_`, safe for Paddle.js, but never use it as an API key.
- `LIVE_WEBHOOK_SECRET`: unique Paddle Live notification destination secret (not sandbox).
- `LIVE_API_KEY`: secret server-side key with `customer_portal_session.write` permission (used only when portal is enabled).
- Configure Paddle Live notification destination `https://magicscore.pro/billing/paddle/live/webhook/` for `subscription.created`, `subscription.updated`, `subscription.activated`, `subscription.canceled`, `subscription.paused`, `subscription.past_due`, `subscription.resumed`, `subscription.trialing`.
- Paddle Live `Checkout > Checkout configuration`: use the approved domain for default payment link and verify payment methods. Paddle Sandbox IDs/secrets must not be reused.
- Optional local Sandbox portal tests may set `MAGICSCORE_PADDLE_SANDBOX_PORTAL_ENABLED=1` and `MAGICSCORE_PADDLE_SANDBOX_API_KEY` in local .env; they cannot affect production.

## Activation sequence (when approved)

1. Complete account/merchant verification and owner/legal review.
2. Verify the Live product and recurring **$6/month** price in the Paddle dashboard.
3. Deploy vetted code and run migration (safe default: all feature flags off).
4. Configure Live webhook destination and signing secret. Turn **only** `LIVE_WEBHOOK_ENABLED=1` on, verify a simulated signed event is acknowledged and **does not** grant access. Confirm forged, incorrect and expired signatures return 401.
5. Turn `LIVE_PORTAL_ENABLED=1` on with a properly scoped API key. Portal is only visible to users with a matching Live subscription.
6. Last, after checkout domain approval and full readiness, deliberately turn **`LIVE_CHECKOUT_ENABLED=1`** on. Test an actual Live checkout only when compliant with Paddle's live testing guidance; confirm signed event, PRO grant, cancellation and expiry.
7. Emergency stop for **new purchases**: set `LIVE_CHECKOUT_ENABLED=0` without turning off webhooks or portal. This keeps existing paid users' subscription state and cancellations working.

## Verification before merge/deploy

Run in an isolated local git worktree with local `.env`, Django test DB and `DEBUG` overrides:

```bash
python manage.py test web.test_paddle_billing web.test_paddle_live web.test_account web.test_product_i18n_surface --noinput
python manage.py check
python manage.py makemigrations --check --dry-run
```

Do not merge/deploy if regression tests, migrations or environment boundary checks fail. No HTTP call to Paddle is made by the automated Live tests. No production changes required while Paddle status remains `in review`.
