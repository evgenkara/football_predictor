from django.test import TestCase
from django.urls import reverse


class Pass2ProductSurfaceTests(TestCase):
    def test_home_has_shared_legal_footer(self):
        response = self.client.get(
            reverse("web:home")
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertContains(
            response,
            'class="site-footer"',
        )

        for route_name in (
            "policy",
            "privacy-policy",
            "cookie-policy",
            "terms",
        ):
            self.assertContains(
                response,
                f'href="{reverse(f"web:{route_name}")}"',
            )

    def test_all_legal_routes_render(self):
        for route_name in (
            "policy",
            "privacy-policy",
            "cookie-policy",
            "terms",
        ):
            with self.subTest(
                route_name=route_name
            ):
                response = self.client.get(
                    reverse(
                        f"web:{route_name}"
                    )
                )

                self.assertEqual(
                    response.status_code,
                    200,
                )
