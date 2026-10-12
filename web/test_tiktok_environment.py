from django.test import (
    SimpleTestCase,
    override_settings,
)

from web.tiktok_views import (
    tiktok_integration_key,
)


class TikTokEnvironmentTests(SimpleTestCase):
    @override_settings(
        TIKTOK_ENVIRONMENT="sandbox"
    )
    def test_sandbox_uses_separate_credential(self):
        self.assertEqual(
            tiktok_integration_key(),
            "magicscore-primary-sandbox",
        )

    @override_settings(
        TIKTOK_ENVIRONMENT="production"
    )
    def test_production_uses_separate_credential(self):
        self.assertEqual(
            tiktok_integration_key(),
            "magicscore-primary-production",
        )
