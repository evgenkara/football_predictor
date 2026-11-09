"""Single bounded integration test suite for the sandbox-only Paddle path."""
import hashlib
import hmac
import json
import time
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from api.models import PaddleBillingEvent, PaddleCheckoutIntent, PaddleSubscription
from predictions.services.product_entitlements import FREE, PRO, ProductEntitlementService

PRICE_ID = "pri_01m5hqdxm6tqsqxcj6y1z4vp4d"
SECRET = "pdl_ntfset_test_only_do_not_use_live"

SANDBOX = {
    "DEBUG": True,
    "MAGICSCORE_PUBLIC_CHECKOUT_ENABLED": True,
    "MAGICSCORE_PADDLE_SANDBOX_ENABLED": True,
    "MAGICSCORE_PADDLE_SANDBOX_CLIENT_TOKEN": "test_local_token",
    "MAGICSCORE_PADDLE_SANDBOX_PRICE_ID": PRICE_ID,
    "MAGICSCORE_PADDLE_SANDBOX_WEBHOOK_SECRET": SECRET,
}


@override_settings(**SANDBOX)
class PaddleSandboxTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="paddle-demo",
            password="SecureDemoPass2026!",
            email="paddle@example.com",
        )
        self.client.force_login(self.user)
        self.intent = PaddleCheckoutIntent.objects.create(user=self.user)

    def webhook(self, payload, *, secret=SECRET, signed_time=None, signature=None):
        body = json.dumps(payload).encode()
        ts = int(time.time()) if signed_time is None else signed_time
        signature = signature or hmac.new(
            secret.encode(), str(ts).encode() + b":" + body, hashlib.sha256
        ).hexdigest()
        return self.client.post(
            reverse("web:paddle-webhook"),
            data=body,
            content_type="application/json",
            HTTP_PADDLE_SIGNATURE=f"ts={ts};h1={signature}",
        )

    def event(self, *, event_id=None, sub_id=None, intent=None,
              status="active", price_id=PRICE_ID, occurred_at=None):
        return {
            "event_id": event_id or "evt_" + uuid.uuid4().hex[:26],
            "event_type": "subscription.updated",
            "occurred_at": occurred_at or timezone.now().isoformat(),
            "data": {
                "id": sub_id or "sub_" + uuid.uuid4().hex[:26],
                "customer_id": "ctm_example",
                "status": status,
                "items": [{"price": {"id": price_id}, "quantity": 1}],
                "current_billing_period": {
                    "ends_at": (timezone.now() + timedelta(days=30)).isoformat(),
                },
                "custom_data": {
                    "magicscore_checkout_intent": str(intent or self.intent.pk),
                },
            },
        }

    def test_checkout_generates_server_side_intent_without_granting_pro(self):
        response = self.client.get(reverse("web:paddle-checkout"))
        self.assertEqual(response.status_code, 200)
        config = response.context["checkout_config"]
        self.assertEqual(config["priceId"], PRICE_ID)
        self.assertNotEqual(config["intent"], str(self.intent.pk))
        self.assertTrue(PaddleCheckoutIntent.objects.filter(
            pk=config["intent"], user=self.user,
        ).exists())
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    @override_settings(MAGICSCORE_PUBLIC_CHECKOUT_ENABLED=False)
    def test_public_checkout_disabled_even_when_legacy_flags_enabled(self):
        existing = PaddleCheckoutIntent.objects.count()
        self.assertEqual(self.client.get(reverse("web:paddle-checkout")).status_code, 404)
        self.assertEqual(PaddleCheckoutIntent.objects.count(), existing)

    def test_unsigned_and_forged_webhook_cannot_grant_access(self):
        event = self.event()
        response = self.client.post(
            reverse("web:paddle-webhook"),
            data=json.dumps(event),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.webhook(event, secret="wrong").status_code, 401)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    def test_signed_paddle_simulator_event_is_acked_without_grant(self):
        # Actual Paddle simulator sends ntfsimevt_ ids, not evt_.
        event = self.event(event_id="ntfsimevt_" + uuid.uuid4().hex[:26])
        response = self.webhook(event)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "simulated")
        self.assertEqual(PaddleSubscription.objects.count(), 0)
        self.assertEqual(PaddleBillingEvent.objects.count(), 0)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    def test_simulator_payload_without_identity_is_acknowledged(self):
        event = {
            "event_id": "ntfsimevt_" + uuid.uuid4().hex[:26],
            "event_type": "subscription.created",
            "occurred_at": timezone.now().isoformat(),
            "data": {"id": "sub_simulation", "custom_data": None},
        }
        response = self.webhook(event)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "simulated")
        self.assertFalse(PaddleCheckoutIntent.objects.filter(
            claimed_subscription_id__isnull=False,
        ).exclude(claimed_subscription_id="").exists())
        self.assertEqual(PaddleSubscription.objects.count(), 0)

    def test_unsigned_simulator_event_is_still_rejected(self):
        event = self.event(event_id="ntfsimevt_" + uuid.uuid4().hex[:26])
        response = self.client.post(
            reverse("web:paddle-webhook"),
            data=json.dumps(event),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(PaddleSubscription.objects.count(), 0)

    def test_expired_signature_is_rejected(self):
        response = self.webhook(self.event(), signed_time=int(time.time()) - 1000)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(PaddleSubscription.objects.count(), 0)

    def test_signed_event_grants_access_and_duplicate_is_idempotent(self):
        event = self.event()
        self.assertEqual(self.webhook(event).status_code, 200)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, PRO)
        self.assertEqual(self.webhook(event).json()["result"], "duplicate")
        self.assertEqual(PaddleBillingEvent.objects.count(), 1)
        self.assertEqual(PaddleSubscription.objects.count(), 1)

    def test_unissued_checkout_intent_and_wrong_price_are_ignored(self):
        unknown_intent = self.event(intent=uuid.uuid4())
        self.assertEqual(self.webhook(unknown_intent).json()["result"], "ignored")
        wrong_price = self.event(price_id="pri_unrecognized")
        self.assertEqual(self.webhook(wrong_price).json()["result"], "ignored")
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    def test_token_cannot_be_claimed_by_second_subscription(self):
        first = self.event()
        self.webhook(first)
        second = self.event()
        self.assertEqual(self.webhook(second).json()["result"], "ignored")
        self.assertEqual(PaddleSubscription.objects.count(), 1)

    def test_out_of_order_event_does_not_reactivate_canceled_pro(self):
        t0 = timezone.now()
        original = self.event(occurred_at=t0.isoformat())
        sub_id = original["data"]["id"]
        self.webhook(original)
        canceled = self.event(
            sub_id=sub_id,
            status="canceled",
            occurred_at=(t0 + timedelta(seconds=3)).isoformat(),
        )
        self.webhook(canceled)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)
        stale = self.event(
            sub_id=sub_id,
            occurred_at=(t0 + timedelta(seconds=1)).isoformat(),
        )
        self.webhook(stale)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    def test_expired_period_does_not_grant_pro(self):
        event = self.event()
        event["data"]["current_billing_period"]["ends_at"] = (
            timezone.now() - timedelta(seconds=1)
        ).isoformat()
        self.webhook(event)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    @override_settings(DEBUG=False)
    def test_production_never_accepts_sandbox_provisioning(self):
        self.assertEqual(self.client.get(reverse("web:paddle-checkout")).status_code, 404)
        self.assertEqual(self.webhook(self.event()).status_code, 404)
        self.assertEqual(ProductEntitlementService.for_user(self.user).plan, FREE)

    def test_subscription_cannot_transfer_to_another_account(self):
        event = self.event()
        self.webhook(event)
        other = get_user_model().objects.create_user(
            username="other-paddle", password="SecureDemoPass2026!"
        )
        self.assertEqual(ProductEntitlementService.for_user(other).plan, FREE)
