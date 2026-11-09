"""Bounded regression suite for Paddle Live isolation and portal security.

No Paddle HTTP calls: portal API is mocked. No real payments or network.
"""
import hashlib
import hmac
import json
import time
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from api.models import PaddleBillingEvent, PaddleCheckoutIntent, PaddleSubscription
from predictions.services.product_entitlements import FREE, PRO, ProductEntitlementService
from web.services.paddle_billing import paid_pro_subscription

LIVE_PRICE = "pri_live_verified_monthly_6"
LIVE_SECRET = "pdl_ntfset_live_mock_only"
LIVE_TOKEN = "live_client_mock_only"
LIVE_API_KEY = "pdl_live_apikey_mock_only"
CUSTOMER_ID = "ctm_" + "a" * 26

LIVE_WEBHOOK = {
    "DEBUG": False,
    "MAGICSCORE_PADDLE_LIVE_WEBHOOK_ENABLED": True,
    "MAGICSCORE_PADDLE_LIVE_CHECKOUT_ENABLED": False,
    "MAGICSCORE_PADDLE_LIVE_PORTAL_ENABLED": False,
    "MAGICSCORE_PADDLE_LIVE_PRICE_ID": LIVE_PRICE,
    "MAGICSCORE_PADDLE_LIVE_CLIENT_TOKEN": LIVE_TOKEN,
    "MAGICSCORE_PADDLE_LIVE_WEBHOOK_SECRET": LIVE_SECRET,
    "MAGICSCORE_PADDLE_LIVE_API_KEY": LIVE_API_KEY,
    "MAGICSCORE_PADDLE_SANDBOX_ENABLED": True,
    "MAGICSCORE_PADDLE_SANDBOX_WEBHOOK_SECRET": "pdl_ntfset_sandbox_different",
    "MAGICSCORE_PADDLE_SANDBOX_PRICE_ID": "pri_sandbox_different",
    "MAGICSCORE_PADDLE_SANDBOX_CLIENT_TOKEN": "test_sandbox",
}


@override_settings(**LIVE_WEBHOOK)
class PaddleLiveTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="live-buyer", email="livebuyer@example.com",
            password="TestPassNeverUse2026!",
        )
        self.other = get_user_model().objects.create_user(
            username="other-buyer", email="otherbuyer@example.com",
            password="TestPassNeverUse2026!",
        )
        self.client.force_login(self.user)
        self.intent = PaddleCheckoutIntent.objects.create(
            user=self.user, environment="live"
        )

    def event(self, *, sub_id=None, status="active", price_id=LIVE_PRICE,
              intent=None, event_id=None, occurred_at=None, customer_id=CUSTOMER_ID):
        return {
            "event_id": event_id or "evt_" + uuid.uuid4().hex[:26],
            "event_type": "subscription.updated",
            "occurred_at": occurred_at or timezone.now().isoformat(),
            "data": {
                "id": sub_id or "sub_" + uuid.uuid4().hex[:26],
                "customer_id": customer_id,
                "status": status,
                "items": [{"price": {"id": price_id}, "quantity": 1}],
                "current_billing_period": {
                    "ends_at": (timezone.now() + timedelta(days=30)).isoformat()
                },
                "custom_data": {
                    "magicscore_checkout_intent": str(intent or self.intent.pk),
                },
            },
        }

    def webhook(self, event, *, secret=LIVE_SECRET, timestamp=None):
        body = json.dumps(event).encode("utf-8")
        ts = int(time.time()) if timestamp is None else timestamp
        digest = hmac.new(
            secret.encode(), str(ts).encode() + b":" + body, hashlib.sha256,
        ).hexdigest()
        return self.client.post(
            reverse("web:paddle-live-webhook"), data=body,
            content_type="application/json",
            HTTP_PADDLE_SIGNATURE=f"ts={ts};h1={digest}",
        )

    def test_live_checkout_locked_even_with_signed_webhook_enabled(self):
        self.assertEqual(self.client.get(reverse("web:paddle-checkout")).status_code, 404)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)
        self.assertFalse(PaddleSubscription.objects.exists())

    @override_settings(MAGICSCORE_PADDLE_LIVE_CHECKOUT_ENABLED=True,
                       MAGICSCORE_PUBLIC_CHECKOUT_ENABLED=True)
    def test_live_checkout_uses_only_live_price_token_and_intent(self):
        response = self.client.get(reverse("web:paddle-checkout"))
        self.assertEqual(response.status_code, 200)
        conf = response.context["checkout_config"]
        self.assertEqual(conf["environment"], "live")
        self.assertEqual(conf["priceId"], LIVE_PRICE)
        self.assertEqual(conf["token"], LIVE_TOKEN)
        self.assertTrue(PaddleCheckoutIntent.objects.filter(
            pk=conf["intent"], user=self.user, environment="live",
        ).exists())
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    @override_settings(MAGICSCORE_PADDLE_LIVE_CHECKOUT_ENABLED=True,
                       MAGICSCORE_PADDLE_LIVE_WEBHOOK_ENABLED=False)
    def test_checkout_remains_off_without_live_webhook(self):
        self.assertEqual(self.client.get(reverse("web:paddle-checkout")).status_code, 404)

    @override_settings(DEBUG=True, MAGICSCORE_PADDLE_LIVE_CHECKOUT_ENABLED=True)
    def test_debug_cannot_accept_live_money_or_live_webhooks(self):
        self.assertEqual(self.client.get(reverse("web:paddle-live-webhook")).status_code, 405)
        self.assertEqual(self.webhook(self.event()).status_code, 404)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    @override_settings(MAGICSCORE_PADDLE_LIVE_WEBHOOK_ENABLED=False)
    def test_live_webhook_disabled_by_default_when_flag_off(self):
        self.assertEqual(self.webhook(self.event()).status_code, 404)
        self.assertEqual(PaddleSubscription.objects.count(), 0)

    @override_settings(MAGICSCORE_PADDLE_LIVE_CHECKOUT_ENABLED=True,
                       MAGICSCORE_PADDLE_LIVE_CLIENT_TOKEN="test_wrong_environment")
    def test_live_checkout_rejects_sandbox_client_token(self):
        self.assertEqual(self.client.get(reverse("web:paddle-checkout")).status_code, 404)

    @override_settings(MAGICSCORE_PADDLE_LIVE_WEBHOOK_SECRET="pdl_ntfset_sandbox_different")
    def test_reused_sandbox_signing_secret_disables_live(self):
        self.assertEqual(self.webhook(self.event()).status_code, 404)

    def test_forged_wrong_secret_and_old_signature_rejected(self):
        event = self.event()
        no_sig = self.client.post(
            reverse("web:paddle-live-webhook"), data=json.dumps(event),
            content_type="application/json",
        )
        self.assertEqual(no_sig.status_code, 401)
        self.assertEqual(self.webhook(event, secret="wrong").status_code, 401)
        self.assertEqual(self.webhook(event, timestamp=int(time.time()) - 999).status_code, 401)
        self.assertEqual(PaddleSubscription.objects.count(), 0)

    def test_grant_duplicate_and_revocation_with_stale_event(self):
        t0 = timezone.now()
        first = self.event(occurred_at=t0.isoformat())
        sub_id = first["data"]["id"]
        self.assertEqual(self.webhook(first).json()["result"], "processed")
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, PRO)
        self.assertEqual(self.webhook(first).json()["result"], "duplicate")
        self.assertEqual(PaddleSubscription.objects.count(), 1)
        self.assertEqual(PaddleBillingEvent.objects.count(), 1)
        self.assertEqual(PaddleSubscription.objects.get().environment, "live")

        canceled = self.event(
            sub_id=sub_id, status="canceled",
            occurred_at=(t0 + timedelta(seconds=2)).isoformat(),
        )
        self.assertEqual(self.webhook(canceled).status_code, 200)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)
        stale = self.event(
            sub_id=sub_id, status="active",
            occurred_at=(t0 + timedelta(seconds=1)).isoformat(),
        )
        self.assertEqual(self.webhook(stale).status_code, 200)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    def test_unissued_foreign_and_wrong_price_intents_never_grant(self):
        self.assertEqual(self.webhook(self.event(intent=uuid.uuid4())).json()["result"], "ignored")
        sandbox_intent = PaddleCheckoutIntent.objects.create(user=self.user)
        self.assertEqual(self.webhook(self.event(intent=sandbox_intent.pk)).json()["result"], "ignored")
        self.assertEqual(self.webhook(self.event(price_id="pri_other")).json()["result"], "ignored")
        self.assertEqual(PaddleSubscription.objects.count(), 0)

    def test_never_adopt_existing_sandbox_subscription(self):
        sandbox_sub_id = "sub_" + uuid.uuid4().hex[:26]
        PaddleSubscription.objects.create(
            user=self.other, subscription_id=sandbox_sub_id,
            environment="sandbox", price_id="pri_sandbox_different",
        )
        result = self.webhook(self.event(sub_id=sandbox_sub_id))
        self.assertEqual(result.json()["result"], "ignored")
        self.assertEqual(PaddleSubscription.objects.count(), 1)
        self.assertEqual(ProductEntitlementService.for_user(self.other).plan, FREE)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    def test_known_subscription_cannot_change_customer_identity(self):
        original = self.event()
        sub_id = original["data"]["id"]
        self.webhook(original)
        changed = self.event(sub_id=sub_id, customer_id="ctm_" + "b" * 26)
        self.assertEqual(self.webhook(changed).json()["result"], "ignored")
        self.assertEqual(PaddleSubscription.objects.get().customer_id, CUSTOMER_ID)

    def test_simulator_is_acknowledged_without_any_access(self):
        event = self.event(event_id="ntfsimevt_" + uuid.uuid4().hex[:26])
        self.assertEqual(self.webhook(event).json()["result"], "simulated")
        self.assertEqual(PaddleSubscription.objects.count(), 0)

    def test_expired_period_and_wrong_price_cannot_grant(self):
        e = self.event()
        e["data"]["current_billing_period"]["ends_at"] = (
            timezone.now() - timedelta(days=1)
        ).isoformat()
        self.webhook(e)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)
        e2 = self.event(sub_id=e["data"]["id"], price_id="pri_not_pro")
        self.webhook(e2)
        self.assertIsNone(paid_pro_subscription(self.user))

    @override_settings(MAGICSCORE_PADDLE_LIVE_PORTAL_ENABLED=True)
    def test_portal_is_post_only_and_uses_own_live_customer(self):
        sub_id = "sub_" + "b" * 26
        PaddleSubscription.objects.create(
            user=self.user, environment="live", subscription_id=sub_id,
            customer_id=CUSTOMER_ID, price_id=LIVE_PRICE, status="active",
        )
        self.assertEqual(self.client.get(reverse("web:paddle-customer-portal")).status_code, 405)
        url = (
            "https://customer-portal.paddle.com/"
            "cpl_01j7zbyqs3vah3aafp4jf62qaw?action=overview&token=fake"
        )
        api_response = {
            "data": {"urls": {"general": {"overview": url}}}
        }
        with patch("web.services.paddle_billing.urlopen") as mocked:
            reply = mocked.return_value.__enter__.return_value
            reply.status = 201
            reply.read.return_value = json.dumps(api_response).encode()
            response = self.client.post(reverse("web:paddle-customer-portal"))
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response["Location"], url)
            self.assertIn("no-store", response["Cache-Control"].split(", "))
            req = mocked.call_args.args[0]
            self.assertEqual(req.full_url,
                             "https://api.paddle.com/customers/" + CUSTOMER_ID + "/portal-sessions")
            self.assertEqual(json.loads(req.data), {"subscription_ids": [sub_id]})
            self.assertEqual(req.get_header("Authorization"), "Bearer " + LIVE_API_KEY)
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(reverse("web:paddle-customer-portal")).status_code, 404)

    @override_settings(MAGICSCORE_PADDLE_LIVE_PORTAL_ENABLED=True)
    def test_portal_refuses_untrusted_redirect_and_never_grants(self):
        PaddleSubscription.objects.create(
            user=self.user, environment="live",
            subscription_id="sub_" + "c" * 26, customer_id=CUSTOMER_ID,
            price_id=LIVE_PRICE, status="canceled",
        )
        with patch("web.services.paddle_billing.urlopen") as mocked:
            reply = mocked.return_value.__enter__.return_value
            reply.status = 201
            reply.read.return_value = json.dumps({
                "data": {"urls": {"general": {
                    "overview": "https://attacker.example/cpl_fake?token=steal"
                }}}
            }).encode()
            result = self.client.post(reverse("web:paddle-customer-portal"))
        self.assertEqual(result.status_code, 503)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    @override_settings(MAGICSCORE_PADDLE_LIVE_PORTAL_ENABLED=True)
    def test_portal_csrf_required(self):
        PaddleSubscription.objects.create(
            user=self.user, environment="live",
            subscription_id="sub_" + "d" * 26, customer_id=CUSTOMER_ID,
            price_id=LIVE_PRICE,
        )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(
            csrf_client.post(reverse("web:paddle-customer-portal")).status_code,
            403,
        )

    @override_settings(
        DEBUG=True,
        MAGICSCORE_PADDLE_SANDBOX_PORTAL_ENABLED=True,
        MAGICSCORE_PADDLE_SANDBOX_API_KEY="pdl_sdbx_mock",
    )
    def test_sandbox_portal_uses_sandbox_api_and_sandbox_host(self):
        subscription_id = "sub_" + "f" * 26
        PaddleSubscription.objects.create(
            user=self.user, environment="sandbox",
            subscription_id=subscription_id, customer_id=CUSTOMER_ID,
            price_id="pri_sandbox_different",
        )
        url = (
            "https://sandbox-customer-portal.paddle.com/"
            "cpl_01j7zbyqs3vah3aafp4jf62qaw?action=overview&token=fake"
        )
        with patch("web.services.paddle_billing.urlopen") as mocked:
            reply = mocked.return_value.__enter__.return_value
            reply.status = 201
            reply.read.return_value = json.dumps({
                "data": {"urls": {"general": {"overview": url}}}
            }).encode()
            response = self.client.post(reverse("web:paddle-customer-portal"))
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response["Location"], url)
            req = mocked.call_args.args[0]
            self.assertTrue(req.full_url.startswith("https://sandbox-api.paddle.com/"))
        self.assertEqual(self.webhook(self.event()).status_code, 404)

    def test_portal_feature_off_without_api_requests(self):
        PaddleSubscription.objects.create(
            user=self.user, environment="live",
            subscription_id="sub_" + "e" * 26, customer_id=CUSTOMER_ID,
            price_id=LIVE_PRICE,
        )
        with patch("web.services.paddle_billing.urlopen") as mocked:
            self.assertEqual(
                self.client.post(reverse("web:paddle-customer-portal")).status_code, 404
            )
            mocked.assert_not_called()
