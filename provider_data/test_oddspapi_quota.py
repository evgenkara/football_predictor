from datetime import datetime, timedelta, timezone as dt_timezone

from django.test import TestCase

from provider_data.models import Provider, ProviderEndpoint, ProviderQuotaWindow
from provider_data.services.oddspapi_quota import (
    OddsPapiQuotaCoordinator,
    OddsPapiQuotaDuplicate,
    configure_oddspapi_quota,
    confirm_oddspapi_window,
    request_fingerprint,
)
from provider_data.services.quota import QuotaDenied


UTC = dt_timezone.utc
NOW = datetime(2026, 10, 10, 12, tzinfo=UTC)


class OddsPapiQuotaTests(TestCase):
    def setUp(self):
        self.provider = Provider.objects.create(slug="oddspapi", name="OddsPapi")
        ProviderEndpoint.objects.create(
            provider=self.provider, key="fixtures", capability="odds", path_template="/fixtures",
        )
        self.policy = configure_oddspapi_quota(self.provider, now=NOW)

    def confirm(self, remaining=219):
        return confirm_oddspapi_window(
            self.policy, now=NOW, confirmed_remaining=remaining,
            confirmed_reset=datetime(2026, 10, 11, tzinfo=UTC),
            evidence="provider dashboard checked by operator",
        )

    def test_unknown_remaining_blocks_before_reservation(self):
        coordinator = OddsPapiQuotaCoordinator(self.provider)
        with self.assertRaisesRegex(QuotaDenied, "oddspapi_quota_remaining_unknown"):
            coordinator.reserve("/fixtures", params={"sportId": 10}, source="staging", now=NOW)
        self.assertFalse(ProviderQuotaWindow.objects.exists())

    def test_quota_exhaustion_preserves_five_request_reserve(self):
        self.confirm(remaining=6)
        coordinator = OddsPapiQuotaCoordinator(self.provider)
        coordinator.reserve("/fixtures", params={"page": 1}, source="staging", now=NOW)
        with self.assertRaisesRegex(QuotaDenied, "exhausted"):
            coordinator.reserve("/fixtures", params={"page": 2}, source="staging", now=NOW)
        self.assertEqual(ProviderQuotaWindow.objects.get().used_units, 1)

    def test_restart_and_duplicate_prevention_share_persisted_ledger(self):
        self.confirm()
        OddsPapiQuotaCoordinator(self.provider).reserve(
            "/fixtures", params={"sportId": 10}, source="first", now=NOW,
        )
        restarted = OddsPapiQuotaCoordinator(Provider.objects.get(pk=self.provider.pk))
        with self.assertRaises(OddsPapiQuotaDuplicate):
            restarted.reserve(
                "/fixtures", params={"sportId": 10, "apiKey": "never-fingerprinted"},
                source="second", now=NOW,
            )
        self.assertEqual(ProviderQuotaWindow.objects.get().used_units, 1)

    def test_429_stops_followup_during_cooldown(self):
        self.confirm()
        coordinator = OddsPapiQuotaCoordinator(self.provider)
        receipt = coordinator.reserve("/fixtures", params={"page": 1}, source="staging", now=NOW)
        coordinator.record_response(
            receipt, status=429, headers={"Retry-After": "120"}, size=10, now=NOW,
        )
        decision = coordinator.inspect(now=NOW + timedelta(seconds=60))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "cooldown")

    def test_identity_isolation_and_secret_free_fingerprint(self):
        self.assertEqual(
            request_fingerprint("/fixtures", {"sportId": 10, "apiKey": "secret-a"}),
            request_fingerprint("/fixtures", {"sportId": 10, "apiKey": "secret-b"}),
        )
        self.confirm()
        receipt = OddsPapiQuotaCoordinator(self.provider).reserve(
            "/fixtures", params={"sportId": 10, "apiKey": "secret"}, source="staging", now=NOW,
        )
        self.assertNotIn("secret", str(receipt.reservation.metadata))
