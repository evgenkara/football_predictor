import re
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from api.models import UserFavoriteTeam
from football.models import (
    ExternalTournamentId,
    Match,
    Season,
    Team,
    Tournament,
)
from predictions.models import MagicscorePredictionSnapshot
from predictions.services.product_sync import MODEL_VERSION, SNAPSHOT_LABEL
from web.static_version import static_tree_version


class Product2HomeContractTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.day = timezone.localdate()
        tournament = Tournament.objects.create(
            name="Contract League",
            country_code="ENG",
        )
        season = Season.objects.create(
            tournament=tournament,
            name="2026/27",
        )
        cls.home_team = Team.objects.create(name="Long Home United")
        cls.away_team = Team.objects.create(name="Away City")
        kickoff = timezone.make_aware(
            datetime.combine(cls.day, time(hour=15)),
            timezone.get_current_timezone(),
        )
        cls.match = Match.objects.create(
            tournament=tournament,
            season=season,
            home_team=cls.home_team,
            away_team=cls.away_team,
            start_timestamp=kickoff,
            status="scheduled",
        )

    def setUp(self):
        self.client.cookies["magicscore.favorite_leagues.v1"] = f'[{self.match.tournament_id}]'

    def _home(self):
        return self.client.get(reverse("web:home"))

    def _match_card(self, response):
        html = response.content.decode()
        match_id = re.escape(str(self.match.pk))
        match = re.search(
            rf'<a class="p2-match-card[^>]*data-match-id="{match_id}".*?</a>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        return match.group(0)

    def test_real_match_is_ssr_without_fake_prediction_or_odds(self):
        response = self._home()

        self.assertEqual(response.status_code, 200)
        card = self._match_card(response)
        self.assertIn("Long Home United", card)
        self.assertIn("Away City", card)
        self.assertIn('data-has-prediction="false"', card)
        self.assertIn("Подробный анализ", card)
        self.assertNotIn("p2-probabilities", card)
        self.assertNotIn("p2-odds", card)
        self.assertNotIn("MAGICSCORE PICK", card)

    def test_prediction_without_qualified_selection_has_model_probabilities(self):
        generated_at = self.match.start_timestamp - timedelta(hours=3)
        MagicscorePredictionSnapshot.objects.create(
            match=self.match,
            model_version=MODEL_VERSION,
            snapshot_label=SNAPSHOT_LABEL,
            kickoff=self.match.start_timestamp,
            generated_at=generated_at,
            data_cutoff=generated_at,
            artifact_fit_cutoff=generated_at - timedelta(days=100),
            p_home=.52,
            p_draw=.27,
            p_away=.21,
            predicted_outcome="H",
            confidence=.52,
            high_confidence=False,
            hc_threshold=.745,
            ad_p_home=.52,
            ad_p_draw=.27,
            ad_p_away=.21,
            ad_lambda_home=1.4,
            ad_lambda_away=.9,
            sos_p_home=.52,
            sos_p_draw=.27,
            sos_p_away=.21,
            sos_lambda_home=1.4,
            sos_lambda_away=.9,
            direct_p_home=.52,
            direct_p_draw=.27,
            direct_p_away=.21,
        )

        # Contract: forecast cards are visible to PRO, never to anonymous.
        with patch(
            "web.views.ProductEntitlementService.for_user",
            return_value=SimpleNamespace(plan="pro"),
        ):
            card = self._match_card(self._home())
        self.assertIn('data-has-prediction="true"', card)
        self.assertNotIn('data-has-odds=', card)
        self.assertIn("Вероятности Magicscore", card)
        self.assertIn("p2-probabilities", card)
        self.assertNotIn("p2-odds", card)
        self.assertNotIn("MAGICSCORE PICK", card)

        # Old immutable snapshot must disappear if the match is rescheduled.
        self.match.start_timestamp += timedelta(minutes=30)
        self.match.save(update_fields=["start_timestamp"])
        with patch(
            "web.views.ProductEntitlementService.for_user",
            return_value=SimpleNamespace(plan="pro"),
        ):
            refreshed = self._match_card(self._home())
        self.assertIn('data-has-prediction="false"', refreshed)
        self.assertIn("Вероятности пока недоступны", refreshed)
        self.assertNotIn("p2-probabilities", refreshed)

    def test_desktop_and_mobile_contract_share_one_match_feed(self):
        response = self._home()

        self.assertContains(response, 'class="p2-home-grid"')
        self.assertContains(response, 'class="p2-competitions"')
        self.assertContains(response, 'class="p2-feed"')
        self.assertContains(response, 'class="p2-mobile-filter"')
        self.assertEqual(
            response.content.count(
                f'data-match-id="{self.match.pk}"'.encode()
            ),
            1,
        )

    def test_home_has_one_schedule_h1_and_mobile_hides_complete_hero(self):
        response = self._home()
        html = response.content.decode()
        css = Path("web/static/web/home-product2.css").read_text(encoding="utf-8")
        mobile_css = css.split("@media (max-width: 767px)", 1)[1]

        self.assertEqual(html.count("<h1"), 1)
        self.assertIn('<h1 id="matches-title">', html)
        self.assertIn('<h2 class="p2-hero-heading"', html)
        self.assertIn(".p2-hero {\n        display: none;", mobile_css)
        self.assertNotIn(".p2-feed-header h1 { display: none", mobile_css)

    def test_every_league_is_ssr_collapsed_with_accessible_controls(self):
        response = self._home()
        html = response.content.decode()

        self.assertIn('class="p2-league is-collapsed"', html)
        self.assertIn('class="p2-league-toggle"', html)
        self.assertIn('aria-expanded="false"', html)
        self.assertIn('class="p2-league-favorite"', html)
        self.assertIn('aria-pressed="false"', html)
        self.assertIn('data-label-add=', html)
        self.assertRegex(
            html,
            rf'id="league-matches-{self.match.tournament_id}" hidden',
        )

    def test_hidden_league_body_wins_over_author_display_grid(self):
        css = Path("web/static/web/home-product2.css").read_text(encoding="utf-8")
        grid_rule = css.index(".p2-league-matches {")
        hidden_rule = re.search(
            r"\.p2-league-matches\[hidden\]\s*\{\s*display:\s*none;\s*\}",
            css,
        )

        self.assertIsNotNone(hidden_rule)
        self.assertGreater(hidden_rule.start(), grid_rule)

    def test_favorite_team_does_not_auto_expand_its_league(self):
        user = get_user_model().objects.create_user(
            username="league-contract-user",
            password="league-contract-password",
        )
        UserFavoriteTeam.objects.create(user=user, team=self.home_team)
        self.client.force_login(user)

        html = self._home().content.decode()
        league = re.search(
            rf'<section class="p2-league is-collapsed"[^>]*data-tournament-id="{self.match.tournament_id}".*?</section>',
            html,
            re.DOTALL,
        )

        self.assertIsNotNone(league)
        self.assertIn('aria-expanded="false"', league.group(0))

    def test_default_leagues_resolve_by_provider_identity_without_empty_rows(self):
        provider_ids = ("39", "140", "78", "135", "61", "333")
        expected_ids = []

        for index, provider_id in enumerate(provider_ids):
            tournament = Tournament.objects.create(
                name=f"Verified league {provider_id}",
                country_code=f"X{index}",
            )
            ExternalTournamentId.objects.create(
                tournament=tournament,
                provider="api_football",
                external_id=provider_id,
            )
            expected_ids.append(tournament.pk)

        response = self._home()
        html = response.content.decode()

        self.assertEqual(
            response.context["default_favorite_league_ids"],
            expected_ids,
        )
        self.assertIn(
            'data-default-favorite-league-ids="'
            + ",".join(map(str, expected_ids))
            + '"',
            html,
        )

        for tournament_id in expected_ids:
            self.assertNotIn(
                f'data-tournament-row data-tournament-id="{tournament_id}"',
                html,
            )

    def test_desktop_mobile_and_feed_share_favorite_ordering_contract(self):
        html = self._home().content.decode()

        self.assertEqual(html.count("data-tournament-list"), 1)
        self.assertEqual(html.count("data-competition-catalog"), 2)
        self.assertIn(
            'data-league-section data-tournament-row',
            html,
        )

    def test_default_favorite_without_today_matches_appears_on_future_date(self):
        premier_league = Tournament.objects.create(
            name="Premier League",
            country_code="ENG",
        )
        ExternalTournamentId.objects.create(
            tournament=premier_league,
            provider="api_football",
            external_id="39",
        )
        season = Season.objects.create(
            tournament=premier_league,
            name="Future season",
        )
        future_day = self.day + timedelta(days=2)
        future_match = Match.objects.create(
            tournament=premier_league,
            season=season,
            home_team=self.home_team,
            away_team=self.away_team,
            start_timestamp=timezone.make_aware(
                datetime.combine(future_day, time(hour=17)),
                timezone.get_current_timezone(),
            ),
            status="scheduled",
        )

        # A favorite league remains in the feed even on a day without games.
        self.client.cookies["magicscore.favorite_leagues.v1"] = (
            f'[{self.match.tournament_id},{premier_league.pk}]'
        )
        today_html = self._home().content.decode()
        future_response = self.client.get(
            reverse("web:home"),
            {"date": future_day.isoformat()},
        )
        future_html = future_response.content.decode()
        league_marker = (
            "data-league-section data-tournament-row "
            f'data-tournament-id="{premier_league.pk}"'
        )

        self.assertIn(league_marker, today_html)
        self.assertEqual(future_html.count(league_marker), 1)
        self.assertNotIn(f'data-match-id="{future_match.pk}"', today_html)
        self.assertIn(f'data-match-id="{future_match.pk}"', future_html)
        self.assertIn(
            premier_league.pk,
            future_response.context["default_favorite_league_ids"],
        )

    def test_hero_copy_has_ru_en_and_uk_catalog_translations(self):
        expected = {
            "ru": (
                "ФУТБОЛЬНАЯ АНАЛИТИКА",
                "Футбол в цифрах.",
                "Решения в деталях.",
                "Матчи, вероятности исходов и аналитика Magicscore — в одном спокойном рабочем пространстве.",
                "Смотреть матчи",
                "Бесплатная аналитика",
                "Данные выбранного дня",
                "матчи",
                "завершено",
                "в эфире",
            ),
            "en": (
                "FOOTBALL INTELLIGENCE",
                "Football in numbers.",
                "Decisions in detail.",
                "Matches, outcome probabilities and Magicscore analytics — in one focused workspace.",
                "View matches",
                "Free analytics",
                "Selected day data",
                "matches",
                "finished",
                "live",
            ),
            "uk": (
                "ФУТБОЛЬНА АНАЛІТИКА",
                "Футбол у цифрах.",
                "Рішення в деталях.",
                "Матчі, ймовірності результатів та аналітика Magicscore — в одному зручному робочому просторі.",
                "Переглянути матчі",
                "Безкоштовна аналітика",
                "Дані вибраного дня",
                "матчі",
                "завершено",
                "наживо",
            ),
        }

        for language, strings in expected.items():
            with self.subTest(language=language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                html = self._home().content.decode()

                for translated in strings:
                    self.assertIn(translated, html)

    def test_existing_language_switcher_activates_translated_hero(self):
        for language, headline in (
            ("en", "Football in numbers."),
            ("uk", "Футбол у цифрах."),
            ("ru", "Футбол в цифрах."),
        ):
            with self.subTest(language=language):
                response = self.client.post(
                    reverse("set_language"),
                    {"language": language, "next": reverse("web:home")},
                )

                self.assertRedirects(
                    response,
                    reverse("web:home"),
                    fetch_redirect_response=False,
                )
                self.assertIn(
                    headline,
                    self._home().content.decode(),
                )

    def test_android_teaser_is_disabled_and_has_no_link(self):
        response = self._home()
        html = response.content.decode()
        teaser = re.search(
            r'<section class="p2-side-card p2-android-card".*?</section>',
            html,
            re.DOTALL,
        )

        self.assertIsNotNone(teaser)
        self.assertIn('aria-disabled="true"', teaser.group(0))
        self.assertNotIn("href=", teaser.group(0))
        self.assertIn("Скоро", teaser.group(0))

    def test_rendered_assets_use_current_content_version(self):
        response = self._home()
        expected = f"?v={settings.MAGICSCORE_STATIC_VERSION}"

        self.assertContains(response, expected)
        self.assertContains(
            response,
            f"home-product2.css{expected}",
        )


class StaticAssetVersionTests(SimpleTestCase):
    def test_asset_version_is_stable_and_changes_with_content(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            asset = root / "shell.css"
            asset.write_text("body { color: white; }", encoding="utf-8")

            first = static_tree_version(root)
            self.assertEqual(first, static_tree_version(root))

            asset.write_text("body { color: lime; }", encoding="utf-8")
            second = static_tree_version(root)

        self.assertRegex(first, r"^[0-9a-f]{12}$")
        self.assertRegex(second, r"^[0-9a-f]{12}$")
        self.assertNotEqual(first, second)

    def test_registry_team_logos_do_not_churn_frontend_asset_version(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "shell.css").write_text(
                "body { color: white; }",
                encoding="utf-8",
            )
            logo_directory = root / "team-logos"
            logo_directory.mkdir()
            logo = logo_directory / "1.png"
            logo.write_bytes(b"first-logo")
            first = static_tree_version(root)

            logo.write_bytes(b"changed-logo")
            second = static_tree_version(root)

        self.assertEqual(first, second)
