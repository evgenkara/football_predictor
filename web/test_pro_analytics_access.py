"""PRO disclosure gate: web + Android API share one strict policy, HTTP=0."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from predictions.models import MagicscorePredictionSnapshot
from predictions.services.product_sync import MODEL_VERSION, SNAPSHOT_LABEL
from predictions.services.pro_analytics_access import (
    access_state, final_verified,
)


class ProAnalyticsAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.league = Tournament.objects.create(
            name="PRO Test League", country_code="ENG",
        )
        cls.season = Season.objects.create(
            tournament=cls.league, name="2026/27",
        )
        cls.home_team = Team.objects.create(name="PRO Home")
        cls.away_team = Team.objects.create(name="PRO Away")
        now = timezone.now()
        cls.upcoming = cls._match(now + timedelta(hours=3), "scheduled")
        cls.inplay = cls._match(now - timedelta(minutes=40), "2H", 1, 0)
        cls.finished = cls._match(now - timedelta(hours=6), "FT", 2, 1)
        cls.fake_final = cls._match(now - timedelta(hours=4), "live", 2, 1)
        cls.postponed = cls._match(now - timedelta(hours=5), "PST", 2, 1)
        for match in (cls.upcoming, cls.inplay, cls.finished, cls.fake_final):
            cls._prediction(match)

    @classmethod
    def _match(cls, kickoff, status, home=None, away=None):
        return Match.objects.create(
            tournament=cls.league, season=cls.season,
            home_team=cls.home_team, away_team=cls.away_team,
            start_timestamp=kickoff, status=status,
            home_score=home, away_score=away,
        )

    @classmethod
    def _prediction(cls, match):
        cut = match.start_timestamp - timedelta(hours=3)
        return MagicscorePredictionSnapshot.objects.create(
            match=match, model_version=MODEL_VERSION,
            snapshot_label=SNAPSHOT_LABEL,
            kickoff=match.start_timestamp,
            generated_at=cut,
            data_cutoff=cut,
            artifact_fit_cutoff=cut - timedelta(days=100),
            p_home=.62, p_draw=.22, p_away=.16, predicted_outcome="H",
            confidence=.62, high_confidence=False, hc_threshold=.8,
            ad_p_home=.62, ad_p_draw=.22, ad_p_away=.16,
            ad_lambda_home=1.6, ad_lambda_away=.8,
            sos_p_home=.62, sos_p_draw=.22, sos_p_away=.16,
            sos_lambda_home=1.6, sos_lambda_away=.8,
            direct_p_home=.62, direct_p_draw=.22, direct_p_away=.16,
        )

    def test_strict_final_verification_and_reschedule(self):
        self.assertEqual(access_state(self.upcoming, effective_plan="free"), "LOCKED")
        self.assertEqual(access_state(self.inplay, effective_plan="free"), "LOCKED")
        self.assertEqual(access_state(self.postponed, effective_plan="free"), "LOCKED")
        self.assertEqual(access_state(self.fake_final, effective_plan="free"), "LOCKED")
        self.assertFalse(final_verified(self.fake_final))
        self.assertTrue(final_verified(self.finished))
        self.assertEqual(access_state(self.finished, effective_plan="free"), "PUBLIC")
        self.assertEqual(access_state(self.upcoming, effective_plan="plus"), "LOCKED")
        self.assertEqual(access_state(self.upcoming, effective_plan="pro"), "PRO")

    def test_free_web_and_all_api_surfaces_do_not_leak_pre_match(self):
        match = self.upcoming
        date = timezone.localtime(match.start_timestamp).date().isoformat()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            page = self.client.get(reverse("web:match-detail", args=[match.pk]))
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, 'data-pro-analytics-locked')
            self.assertNotContains(page, 'data-pro-goal-markets')
            self.assertNotContains(page, 'data-pro-set-piece-markets')
            self.assertNotContains(page, 'data-pro-1x2-visual')
            self.assertNotContains(page, "62%")
            self.assertNotContains(page, "mc2-prediction-donut")
            self.assertNotContains(page, "MAGICSCORE ANALYSIS")
            self.assertNotContains(page, "data-probability-profile")
            self.assertIsNone(page.context["prediction"])
            self.assertIsNone(page.context["analysis_narrative"])
            self.assertIsNone(page.context["experimental_goals"])
            self.assertIsNone(page.context["experimental_counts"])

            # Favorite-first homepage excludes this non-pinned test league.
            # Selecting it must not disclose anonymous pre-match analytics.
            unselected = self.client.get(reverse("web:home"), {"date": date})
            self.assertNotContains(
                unselected, f'data-match-id="{match.pk}"'
            )
            self.client.cookies["magicscore.favorite_leagues.v1"] = (
                '["' + str(self.league.pk) + '"]'
            )
            homepage = self.client.get(reverse("web:home"), {"date": date})
            from html import unescape
            import re
            html = unescape(homepage.content.decode())
            card = re.search(
                rf'<a class="p2-match-card[^>]+data-match-id="{match.pk}".*?</a>',
                html, re.DOTALL,
            )
            self.assertIsNotNone(card)
            self.assertIn('data-has-prediction="false"', card.group(0))
            self.assertNotIn("62%", card.group(0))
            api_home = self.client.get(reverse("api_v1:home"), {"date": date})
            self.assertEqual(api_home.status_code, 200)
            rows = [row for league in api_home.json()["leagues"]
                    for row in league["matches"] if row["id"] == match.pk]
            self.assertEqual(len(rows), 1)
            self.assertIsNone(rows[0]["prediction"])

            list_api = self.client.get(reverse("api_v1:match-list"), {"date": date})
            self.assertEqual(list_api.status_code, 200)
            filtered = [x for x in list_api.json()["results"] if x["id"] == match.pk]
            self.assertIsNone(filtered[0]["prediction"])

            details = self.client.get(reverse("api_v1:match-detail", args=[match.pk]))
            self.assertEqual(details.status_code, 200)
            self.assertIsNone(details.json()["prediction"])
            self.assertIsNone(details.json()["official_pick"])
            self.assertEqual(details.json()["access"]["state"], "LOCKED")
            self.assertIn("sections", details.json())

            analysis = self.client.get(
                reverse("api_v1:match-analysis", args=[match.pk]),
            )
            self.assertEqual(analysis.status_code, 200)
            self.assertEqual(analysis.json()["access"]["state"], "LOCKED")
            self.assertNotIn("prediction", analysis.json())
            self.assertNotIn("narrative", analysis.json())

            probability = self.client.get(
                reverse("api_v1:probability-profile", args=[match.pk]),
            )
            self.assertEqual(probability.status_code, 200)
            self.assertEqual(probability.json()["access"]["state"], "LOCKED")
            self.assertNotIn("v091", probability.json())
            self.assertNotIn("market", probability.json())

    def test_registered_free_account_unlocks_web_and_api_without_new_snapshot(self):
        from django.contrib.auth import get_user_model
        from predictions.services.product_entitlements import ProductEntitlementService

        user = get_user_model().objects.create_user(
            username="analytics-free", password="StrongDemoPass2026!",
            email="analytics-free@example.com",
        )
        self.client.force_login(user)
        self.assertEqual(ProductEntitlementService.for_user(user).plan, "free")
        self.assertEqual(access_state(self.upcoming, user), "PRO")
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            web = self.client.get(reverse("web:match-detail", args=[self.upcoming.pk]))
            self.assertEqual(web.status_code, 200)
            self.assertContains(web, "62%")
            self.assertContains(web, "data-pro-premium-dashboard")
            self.assertNotContains(web, "data-pro-analytics-locked")
            self.assertIsNotNone(web.context["analysis_narrative"])

            date = timezone.localtime(self.upcoming.start_timestamp).date().isoformat()
            self.client.cookies["magicscore.favorite_leagues.v1"] = (
                '["' + str(self.upcoming.tournament_id) + '"]'
            )
            home = self.client.get(reverse("web:home"), {"date": date})
            self.assertContains(home, 'data-has-prediction="true"')

            api_home = self.client.get(reverse("api_v1:home"), {"date": date}).json()
            matches = [m for league in api_home["leagues"]
                       for m in league["matches"] if m["id"] == self.upcoming.pk]
            self.assertEqual(len(matches), 1)
            self.assertIsNotNone(matches[0]["prediction"])

            detail = self.client.get(reverse("api_v1:match-detail", args=[self.upcoming.pk])).json()
            self.assertEqual(detail["access"]["state"], "PRO")
            self.assertEqual(detail["prediction"]["probabilities"]["home"], .62)
            analysis = self.client.get(reverse("api_v1:match-analysis", args=[self.upcoming.pk])).json()
            self.assertEqual(analysis["access"]["state"], "PRO")
            probability = self.client.get(reverse("api_v1:probability-profile", args=[self.upcoming.pk])).json()
            self.assertEqual(probability["access"]["state"], "PRO")

    def test_pro_and_confirmed_finished_show_original_snapshot(self):
        pro_entitlement = SimpleNamespace(
            plan="pro", as_dict=lambda: {"plan": "PRO"},
        )
        with patch(
            "predictions.services.product_entitlements.ProductEntitlementService.for_user",
            return_value=pro_entitlement,
        ):
            html = self.client.get(reverse(
                "web:match-detail", args=[self.upcoming.pk],
            ))
            self.assertEqual(html.status_code, 200)
            self.assertContains(html, "62%")
            self.assertContains(html, "РАЗБОР МАТЧА")
            self.assertContains(html, 'data-pro-goal-markets')
            self.assertContains(html, 'data-pro-set-piece-markets')
            self.assertNotContains(html, 'data-pro-1x2-visual')
            self.assertContains(html, 'Экспериментально')
            self.assertContains(html, 'data-market="exact-score"')
            self.assertContains(html, 'data-market="team-totals"')
            self.assertContains(html, 'data-pro-team-total-clarity')
            self.assertContains(html, 'data-team-side="home"')
            self.assertContains(html, 'data-team-side="away"')
            self.assertGreaterEqual(html.content.decode().count('data-pro-split-bars'), 3)
            self.assertContains(html, 'data-not-validated-label')
            self.assertContains(html, 'ТБ 2.5')
            self.assertNotContains(html, "{% endif %}")
            self.assertContains(html, 'data-market="totals"')
            self.assertContains(html, 'data-market="btts"')
            self.assertNotContains(html, 'data-pro-goal-certified-probabilities')
            self.assertContains(html, "Не проверено", count=6)
            self.assertNotContains(html, "SHADOW_NOT_QUALIFIED")
            result = self.client.get(reverse(
                "api_v1:match-detail", args=[self.upcoming.pk],
            )).json()
            self.assertEqual(result["prediction"]["probabilities"]["home"], .62)
            self.assertEqual(result["access"]["state"], "PRO")
        html = self.client.get(reverse(
            "web:match-detail", args=[self.finished.pk],
        ))
        self.assertContains(html, "62%")
        self.assertEqual(html.context["pro_access_state"], "PUBLIC")
        self.assertContains(html, 'data-pro-goal-markets')
        api = self.client.get(reverse(
            "api_v1:match-detail", args=[self.finished.pk],
        )).json()
        self.assertEqual(api["prediction"]["probabilities"]["home"], .62)
        self.assertEqual(api["access"]["state"], "PUBLIC")

    def test_premium_dashboard_copy_charts_and_three_languages(self):
        from django.utils.translation import override

        entitlement = SimpleNamespace(
            plan="pro", as_dict=lambda: {"plan": "PRO"},
        )
        headings = {
            "ru": "Подробная аналитика матча",
            "en": "Detailed match analytics",
            "uk": "Детальний аналіз матчу",
        }
        visible_labels = {
            "ru": ("Общие тоталы", "Обе забьют", "Наиболее вероятный счёт",
                   "Индивидуальные тоталы", "ИСТОРИЯ И ФОРМА",
                   "Форма команд и очные встречи", "П1"),
            "en": ("Match goal totals", "Both teams to score", "Most likely scores",
                   "Team goal totals", "HISTORY AND FORM",
                   "Recent form and head-to-head", "W1"),
            "uk": ("Загальні тотали", "Обидві заб'ють", "Найімовірніший рахунок",
                   "Індивідуальні тотали", "ІСТОРІЯ ТА ФОРМА",
                   "Форма команд і особисті зустрічі", "П1"),
        }
        narrative_labels = {
            "ru": "РАЗБОР МАТЧА",
            "en": "MATCH INSIGHTS",
            "uk": "РОЗБІР МАТЧУ",
        }
        with patch(
            "predictions.services.product_entitlements."
            "ProductEntitlementService.for_user",
            return_value=entitlement,
        ), patch(
            "requests.sessions.Session.request",
            side_effect=AssertionError("Premium dashboard cannot fetch providers"),
        ):
            for language, heading in headings.items():
                with self.subTest(language=language), override(language):
                    page = self.client.get(
                        reverse("web:match-detail", args=[self.upcoming.pk]),
                        HTTP_ACCEPT_LANGUAGE=language,
                    )
                    self.assertEqual(page.status_code, 200)
                    self.assertContains(page, 'data-pro-premium-dashboard')
                    self.assertContains(page, 'data-pro-forecast')
                    self.assertContains(page, 'class="mspro-forecast-pick"')
                    self.assertContains(page, 'class="mspro-forecast-option is-selected"')
                    self.assertNotContains(page, 'mc2-reference-donut')
                    self.assertEqual(
                        page.content.decode().count('class="mspro-ring"'), 1,
                    )
                    self.assertContains(page, heading)
                    for label in visible_labels[language][:4]:
                        self.assertContains(page, f"<h3>{label}</h3>")
                    self.assertContains(page, visible_labels[language][4])
                    self.assertContains(page, visible_labels[language][5])
                    self.assertContains(page, f"<strong>{visible_labels[language][6]}</strong>")
                    self.assertContains(page, narrative_labels[language])
                    self.assertContains(page, 'data-pro-narrative')
                    self.assertContains(page, 'class="mspro-ring"')
                    self.assertContains(page, "--ms-probability:62%")
                    self.assertContains(page, 'data-market="totals"')
                    self.assertContains(page, 'data-market="btts"')
                    self.assertContains(page, 'data-market="exact-score"')
                    self.assertContains(page, 'data-market="team-totals"')
                    self.assertContains(page, 'data-market="corners"')
                    self.assertContains(page, 'data-market="yellow-cards"')
                    self.assertContains(page, 'data-pro-team-total-clarity')
                    self.assertContains(page, 'data-team-side="home"')
                    self.assertContains(page, 'data-team-side="away"')
                    self.assertGreaterEqual(page.content.decode().count('data-pro-split-bars'), 3)
                    self.assertNotContains(page, "ANALYTICS 2.0")
                    self.assertNotContains(page, "SOS ·")
                    self.assertNotContains(page, "SHADOW_NOT_QUALIFIED")
                    self.assertNotContains(page, "{% endif %}")

        # Public after the exact final is verified: same data, no PRO CTA.
        finished = self.client.get(reverse(
            "web:match-detail", args=[self.finished.pk],
        ))
        self.assertContains(finished, "data-pro-premium-dashboard")
        self.assertNotContains(finished, 'class="mspro-premium-mark"')

        # Paywall remains in force before kickoff for anonymous visitors.
        free = self.client.get(reverse(
            "web:match-detail", args=[self.upcoming.pk],
        ))
        self.assertContains(free, 'data-pro-analytics-locked')
        self.assertNotContains(free, "data-pro-premium-dashboard")
        self.assertNotContains(free, 'data-pro-narrative')
        self.assertNotContains(free, 'data-pro-forecast')
        self.assertNotContains(free, "data-pro-goal-markets")
        self.assertNotContains(free, "data-pro-set-piece-markets")

    def test_final_with_invalid_old_kickoff_never_exposes_stale_model(self):
        match = self.finished
        match.start_timestamp = match.start_timestamp + timedelta(minutes=20)
        match.save(update_fields=["start_timestamp"])
        page = self.client.get(reverse("web:match-detail", args=[match.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertIsNone(page.context["prediction"])
        self.assertNotContains(page, 'data-pro-goal-markets')
        payload = self.client.get(reverse(
            "api_v1:match-detail", args=[match.pk],
        )).json()
        self.assertIsNone(payload["prediction"])
