# Magicscore Paddle Sandbox billing

This integration is **disabled by default**, and **sandbox access is blocked unless
DJANGO_DEBUG=1**. It must not be enabled on production.

Catalog: Magicscore PRO, USD 6/month.
Sandbox price ID: `pri_01m5hqdxm6tqsqxcj6y1z4vp4d`

## Sandbox environment (development/staging only)

```env
DJANGO_DEBUG=1
MAGICSCORE_PADDLE_SANDBOX_ENABLED=1
MAGICSCORE_PADDLE_SANDBOX_CLIENT_TOKEN=test_...       # public client token
MAGICSCORE_PADDLE_SANDBOX_WEBHOOK_SECRET=pdl_ntfset_... # SECRET, never commit
```

Client token is not an API key. The existing server API key is **not used** by
this phase. Do not copy private keys or webhook secrets to GitHub or chat.

## Set up Paddle

* Paddle Sandbox → Checkout → Checkout configuration → Default payment link:
  URL must be verified/accepted by Paddle; use your publicly reachable
  `/account/checkout/` route **only after deploying a nonproduction test host**.
* Paddle Sandbox → Notifications → create destination to
  `https://YOUR-SANDBOX-TUNNEL.trycloudflare.com/billing/paddle/webhook/`.
* For local verification **never tunnel directly to Django DEBUG=1 on port 8000**.
  Run `python scripts/paddle_sandbox_webhook_relay.py` on port 8765 and
  `cloudflared tunnel --url http://127.0.0.1:8765` in another terminal.
  The relay forwards only signed-looking webhook POST requests to localhost
  and strips all Django response bodies, preventing public debug tracebacks.
  It does **not** replace Paddle HMAC verification.
* Sandbox notifications require a public URL. Quick Tunnel hostnames change
  each time the tunnel restarts. Update or deactivate the Paddle destination
  when stopping the test tunnel. Never point it at production.
* Events: `subscription.created`, `subscription.updated`, and other
  subscription lifecycle notifications (activated, canceled, paused, past_due,
  resumed, trialing).
* Use the **notification destination's** signing secret, not the API key.
* Enable through `DJANGO_DEBUG=1` only on isolated non-production staging.
  Do not enable it on magicscore.pro. Test local/staging endpoints using Paddle
  event simulator or real Sandbox checkout.

## Security and delivery

* A generated server-side UUID checkout intent connects a paid subscription to
  exactly one user. The browser cannot specify a user ID.
* Webhook raw bytes are verified with HMAC-SHA256 and a 5-minute timestamp window;
  retries are idempotent, and older events cannot undo newer subscription state.
* Entitlement is granted only for `status=active` with a current, non-expired
  billing period and the expected price ID, while Sandbox billing is enabled.
* Browser checkout success is informational, **never** proof of payment.
* Production has no live Paddle integration in this PR.
* Add a separate legal/compliance-approved Live integration before accepting
  real money.

## Validation

```bash
python manage.py makemigrations --check --dry-run
python manage.py test web.test_paddle_billing web.test_account web.test_pro_analytics_access
```
