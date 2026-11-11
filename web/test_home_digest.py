"""Homepage matchday value when the six pinned competitions are quiet."""
from datetime import datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import ExternalTournamentId, Match, Season, Team, Tournament
from web.services.tournament_catalog import catalog_flag_url, _region_for
from web.services.country_regions import country_flag_emoji, region_by_country


class HomeMatchdayDigestTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.day = timezone.localdate()
        cls.favorite = Tournament.objects.create(
            name="Premier League", country_code="ENG",
            raw_data={"api_football": {"country": "England"}},
        )
        cls.other = Tournament.objects.create(
            name="Brazil National League", country_code="BRA",
            raw_data={"api_football": {"country": "Brazil"}},
        )
        ExternalTournamentId.objects.create(
            tournament=cls.favorite, external_id="39", provider="api_football",
        )
        cls.seasons = {
            league.pk: Season.objects.create(tournament=league, name="2026")
            for league in (cls.favorite, cls.other)
        }
        cls.home_team = Team.objects.create(name="Vermelho Home")
        cls.away_team = Team.objects.create(name="Azul Away")
        cls.today_other = cls.make_match(cls.other, 0, "scheduled")
        cls.recent = cls.make_match(cls.favorite, -1, "FT", 2, 1)
        cls.upcoming = cls.make_match(cls.favorite, 1, "scheduled")

    @classmethod
    def make_match(cls, tournament, days, status, hs=None, as_=None):
        date_value = cls.day + timedelta(days=days)
        kickoff = timezone.make_aware(
            datetime.combine(date_value, time(13, 0)),
            timezone.get_current_timezone(),
        )
        return Match.objects.create(
            tournament=tournament, season=cls.seasons[tournament.pk],
            home_team=cls.home_team, away_team=cls.away_team,
            start_timestamp=kickoff, status=status,
            home_score=hs, away_score=as_,
        )

    def test_quiet_favorites_still_render_real_content_and_global_counts(self):
        with patch("requests.sessions.Session.request", side_effect=AssertionError(
            "The homepage must not fetch new football data"
        )):
            response = self.client.get(reverse("web:home"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["matches"], [])
        self.assertEqual(response.context["counts"]["all"], 1)
        self.assertEqual(response.context["counts"]["upcoming"], 1)
        self.assertContains(response, "Сегодня в избранных лигах нет матчей")
        self.assertContains(response, 'class="p2-feed-summary p2-daily-stats"')
        self.assertContains(response, "Всего матчей")
        self.assertContains(response, "Завершено")
        self.assertContains(response, "Последние результаты")
        self.assertContains(response, "Ближайшие матчи")
        for match in (self.today_other, self.recent, self.upcoming):
            self.assertContains(
                response, reverse("web:match-detail", args=[match.pk]),
            )
        self.assertEqual(response.content.count(b'class="p2-match-card'), 0)

    def test_compact_digest_does_not_duplicate_selected_favorites(self):
        self.make_match(self.favorite, 0, "scheduled")
        response = self.client.get(reverse("web:home"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["matches"]), 1)
        self.assertEqual(len(response.context["home_digest"]["other_today"]), 1)
        self.assertEqual(
            response.context["home_digest"]["other_today"][0].pk,
            self.today_other.pk,
        )

    def test_digest_bounded_with_many_tournament_fixtures(self):
        for i in range(20):
            tournament = Tournament.objects.create(
                name=f"Regional {i}", country_code="BRA",
            )
            season = Season.objects.create(tournament=tournament, name="2026")
            Match.objects.create(
                tournament=tournament, season=season,
                home_team=self.home_team, away_team=self.away_team,
                start_timestamp=self.today_other.start_timestamp,
                status="scheduled",
            )
        response = self.client.get(reverse("web:home"))
        digest = response.context["home_digest"]
        self.assertLessEqual(len(digest["other_today"]), 8)
        self.assertLessEqual(len(digest["recent"]), 5)
        self.assertLessEqual(len(digest["upcoming"]), 5)
        self.assertLessEqual(
            response.content.count(b'class="p2-digest-row"'), 8,
        )

    def test_important_matchday_html_precedes_the_country_catalog(self):
        response = self.client.get(reverse("web:home"))
        html = response.content.decode()
        self.assertLess(
            html.index('class="p2-feed" id="matches"'),
            html.index('class="p2-catalog-shell" data-catalog-shell'),
        )
        self.assertLess(
            html.index('class="p2-day-briefing"'),
            html.index('class="p2-region-catalog"'),
        )
        self.assertEqual(html.count('class="p2-day-stat'), 4)
        self.assertContains(response, "/static/web/flags/england.svg")
        self.assertNotContains(response, 'class="p2-wide-wings"')
        self.assertContains(response, "web/branding/hero-stadium.webp")
        photo = Path(__file__).resolve().parent / "static/web/branding/hero-stadium.webp"
        self.assertTrue(photo.is_file())
        raw_photo = photo.read_bytes()
        self.assertEqual(raw_photo[:4], b"RIFF")
        self.assertEqual(raw_photo[8:12], b"WEBP")
        self.assertLess(len(raw_photo), 100_000)

    def test_local_czech_flag_and_globe_for_international_tournaments(self):
        from web.services.tournament_catalog import build_tournament_catalog

        czech = Tournament.objects.create(
            name="First Czech League", country_code="CZE",
            raw_data={"api_football": {"country": "Czech Republic"}},
        )
        asian = Tournament.objects.create(
            name="AFC Champions League", country_code="",
            raw_data={"api_football": {"country": "World"}},
        )
        with patch("web.services.tournament_catalog._catalog_tournament_ids",
                   return_value=[czech.pk, asian.pk]):
            groups = build_tournament_catalog()
        rows = [
            item for group in groups for country in group["countries"]
            for item in country["tournaments"]
        ]
        self.assertEqual(
            next(row["flag_asset"] for row in rows if row["id"] == czech.pk),
            "web/flags/czechia.svg",
        )
        self.assertEqual(
            next(row["flag_asset"] for row in rows if row["id"] == asian.pk),
            "web/flags/globe.svg",
        )

    def test_away_crest_follows_away_team_name_in_matchday_rows(self):
        def attach_test_logos(matches, tournaments):
            for match in matches:
                match.home_logo_url = "/static/test-home.png"
                match.away_logo_url = "/static/test-away.png"
                match.tournament_logo_url = None

        with patch("web.views._attach_media", side_effect=attach_test_logos):
            response = self.client.get(reverse("web:home"))
        html = response.content.decode()
        row_start = html.index('class="p2-digest-teams"')
        row_end = html.index('class="p2-digest-score', row_start)
        row = html[row_start:row_end]
        self.assertLess(row.index("test-home.png"), row.index("Vermelho Home"))
        self.assertLess(row.index("Vermelho Home"), row.index("Azul Away"))
        self.assertLess(row.index("Azul Away"), row.index("test-away.png"))

    def test_uk_football_nation_flags_are_local_not_union_jack(self):
        from web.services.tournament_catalog import (
            build_tournament_catalog, catalog_flag_url, uk_football_flag_asset,
        )
        cases = (
            ("Scotland", "SCO", "web/flags/scotland.svg"),
            ("Wales", "WAL", "web/flags/wales.svg"),
            ("Northern Ireland", "NIR", "web/flags/northern-ireland.svg"),
        )
        fixtures = []
        for name, code, expected in cases:
            with self.subTest(football_nation=name):
                self.assertEqual(uk_football_flag_asset(name=name), expected)
                self.assertEqual(uk_football_flag_asset(code=code), expected)
                self.assertIsNone(catalog_flag_url(country_code=code, provider_country=name))
                self.assertIsNone(catalog_flag_url(provider_country=name))
            fixtures.append(Tournament.objects.create(
                name=f"{name} Premier League", country_code=code,
                raw_data={"api_football": {"country": name}},
            ))
        with patch("web.services.tournament_catalog._catalog_tournament_ids",
                   return_value=[fixture.pk for fixture in fixtures]):
            groups = build_tournament_catalog()
        flags = {
            item["id"]: (item["flag_asset"], item["flag"], item["flag_emoji"])
            for region in groups for country in region["countries"]
            for item in country["tournaments"]
        }
        for fixture, (_, _, asset) in zip(fixtures, cases):
            self.assertEqual(flags[fixture.pk], (asset, None, ""))
            from pathlib import Path
            self.assertTrue(
                (Path(__file__).resolve().parent / "static" / asset).is_file()
            )

    def test_scottish_match_fallback_uses_scotland_flag(self):
        import json

        scotland = Tournament.objects.create(
            name="Scottish Domestic League", country_code="SCO",
            raw_data={"api_football": {"country": "Scotland"}},
        )
        season = Season.objects.create(tournament=scotland, name="2026")
        fixture = Match.objects.create(
            tournament=scotland, season=season,
            home_team=self.home_team, away_team=self.away_team,
            start_timestamp=self.today_other.start_timestamp, status="scheduled",
        )
        self.client.cookies["magicscore.favorite_leagues.v1"] = json.dumps([scotland.pk])
        response = self.client.get(reverse("web:home"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(fixture.pk, [m.pk for m in response.context["matches"]])
        self.assertContains(response, "/static/web/flags/scotland.svg")
        self.assertNotContains(response, "media.api-sports.io/flags/sco.svg")

    def test_sidebar_single_heading_and_layout_contract(self):
        response = self.client.get(reverse("web:home"))
        self.assertContains(response, 'id="competitions-title">Турниры</h2>')
        self.assertNotContains(response, "Страны и турниры")
        css = (Path(__file__).resolve().parent / "static/web/home-product2.css").read_text(
            encoding="utf-8"
        )
        self.assertIn("/* HOME v7 — one rail title;", css)
        self.assertIn("scrollbar-gutter: auto;", css)
        self.assertIn("/* HOME v8 — compact football scoreline;", css)
        self.assertIn("grid-template-columns: minmax(0, 1fr) 12px minmax(0, 1fr);", css)
        self.assertIn("height: 53px;", css)

    def test_digest_long_tournament_and_team_order_are_stable(self):
        self.other.name = "Extremely Long Football Development Tournament Name"
        self.other.save(update_fields=["name"])
        response = self.client.get(reverse("web:home"))
        html = response.content.decode()
        start = html.index('class="p2-digest-row"')
        end = html.index('class="p2-digest-score', start)
        row = html[start:end]
        self.assertIn('class="p2-digest-competition-name"', row)
        self.assertIn("Extremely Long Football Development Tournament Name", row)
        self.assertIn('class="p2-digest-home-name"', row)
        self.assertIn('class="p2-digest-away-name"', row)
        self.assertLess(row.index("Vermelho Home"), row.index("—"))
        self.assertLess(row.index("—"), row.index("Azul Away"))
        self.assertIn('class="p2-digest-crest-placeholder"', row)

    def test_compact_scoreline_layout_and_distinct_live_clock(self):
        self.today_other.status = "live"
        self.today_other.home_score = 3
        self.today_other.away_score = 0
        self.today_other.raw_data = {
            "api_football": {"fixture": {"status": {"short": "2H", "elapsed": 88}}}
        }
        self.today_other.save(update_fields=["status", "home_score", "away_score", "raw_data"])
        response = self.client.get(reverse("web:home"))
        html = response.content.decode()
        start = html.index('class="p2-digest-row"')
        end = html.index('class="p2-digest-chevron"', start)
        row = html[start:end]
        self.assertIn('class="p2-digest-side p2-digest-side--home"', row)
        self.assertIn('class="p2-digest-side p2-digest-side--away"', row)
        self.assertIn('class="p2-digest-score"', row)
        self.assertIn('class="p2-digest-minute"', row)
        self.assertLess(row.index("Vermelho Home"), row.index("—"))
        self.assertLess(row.index("—"), row.index("Azul Away"))
        self.assertLess(row.index("3:0"), row.index("88′"))
        css = (Path(__file__).resolve().parent / "static/web/home-product2.css").read_text(encoding="utf-8")
        self.assertIn("/* HOME v8 — compact football scoreline;", css)
        self.assertIn("max-height: 53px;", css)
        self.assertIn("text-wrap: balance;", css)
        self.assertIn("max-width: min(100%, 132px);", css)
        self.assertIn(".p2-digest-score.is-kickoff", css)

    def test_bottom_legal_links_translate_into_three_languages(self):
        for language, terms, refunds in (
            ("ru", "Условия", "Возвраты"),
            ("uk", "Умови", "Повернення"),
            ("en", "Terms", "Refunds"),
        ):
            with self.subTest(language=language):
                response = self.client.get(
                    reverse("web:home"), HTTP_ACCEPT_LANGUAGE=language
                )
                self.assertContains(
                    response, f'href="{reverse("web:terms")}">{terms}</a>', html=False
                )
                self.assertContains(
                    response, f'href="{reverse("web:refund-policy")}">{refunds}</a>',
                    html=False,
                )

    def test_real_imported_live_minute_is_visible_in_digest(self):
        self.today_other.status = "live"
        self.today_other.home_score = 1
        self.today_other.away_score = 1
        self.today_other.raw_data = {
            "api_football": {
                "fixture": {"status": {"short": "2H", "elapsed": 72}}
            }
        }
        self.today_other.save(update_fields=[
            "status", "home_score", "away_score", "raw_data",
        ])
        response = self.client.get(reverse("web:home"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["counts"]["live"], 1)
        self.assertEqual(response.context["home_digest"]["filters"]["live"], 1)
        self.assertContains(response, 'data-digest-state="live"')
        self.assertContains(response, "72′")
        self.assertContains(response, 'class="p2-digest-live"')
        self.assertContains(response, 'data-digest-filter="live"')

    def test_no_fabricated_live_minute_without_provider_clock(self):
        self.today_other.status = "live"
        self.today_other.raw_data = {}
        self.today_other.save(update_fields=["status", "raw_data"])
        response = self.client.get(reverse("web:home"))
        item = response.context["home_digest"]["other_today"][0]
        self.assertEqual(item.web_status_label, "LIVE")
        self.assertContains(response, 'data-digest-state="live"')

    def test_africa_asia_and_americas_do_not_fall_into_world(self):
        for name, expected in (
            ("Burundi", "africa"),
            ("Benin", "africa"),
            ("Botswana", "africa"),
            ("Bangladesh", "asia"),
            ("Kyrgyzstan", "asia"),
            ("Barbados", "americas"),
            ("Fiji", "oceania"),
            ("Finland", "europe"),
        ):
            with self.subTest(country=name):
                tournament = Tournament(
                    name="Domestic League", country_code="",
                )
                self.assertEqual(_region_for(tournament, name), expected)
                self.assertEqual(region_by_country(name=name), expected)
        self.assertEqual(region_by_country(code="BI"), "africa")
        self.assertEqual(region_by_country(code="BN"), "asia")
        self.assertIsNone(region_by_country(name="World"))
        self.assertEqual(
            _region_for(Tournament(name="Mysteryland First League"), "Mysteryland"),
            "other",
        )
        self.assertEqual(
            _region_for(Tournament(name="World Cup"), "World"), "world",
        )
        self.assertEqual(
            _region_for(Tournament(name="Unknown Domestic League"), "World"),
            "other",
        )
        for code, region in (("ALB", "europe"), ("AGO", "africa"),
                             ("BEN", "africa"), ("BHR", "asia")):
            with self.subTest(legacy_country_code=code):
                self.assertEqual(
                    _region_for(Tournament(name="Domestic League", country_code=code), "World"),
                    region,
                )

    def test_legacy_iso_country_code_shows_country_instead_of_world(self):
        country = Tournament.objects.create(
            name="Burundi National League", country_code="BI",
            raw_data={"api_football": {"country": "World"}},
        )
        # The catalog is built from canonical identity, even without a
        # country field in the provider's legacy raw JSON.
        from web.services.country_regions import EXTRA_NAME_BY_CODE
        self.assertEqual(EXTRA_NAME_BY_CODE["BI"], "Burundi")
        self.assertEqual(_region_for(country, "World"), "africa")

    def test_native_flags_work_without_remote_svg_requests(self):
        self.assertEqual(
            country_flag_emoji(country_name="Burundi"), "🇧🇮",
        )
        self.assertEqual(
            country_flag_emoji(country_name="England", known_iso2={
                "England": "gb",
            }), "🇬🇧",
        )
        self.assertEqual(country_flag_emoji(country_name="World"), "")
        response = self.client.get(reverse("web:home"))
        self.assertContains(response, 'class="p2-country-flag"')
        self.assertNotContains(response, 'src="https://media.api-sports.io/flags/zz.svg"')

    def test_country_flags_from_known_codes_not_guesses(self):
        self.assertEqual(
            catalog_flag_url(country_code="ENG"),
            "https://media.api-sports.io/flags/gb.svg",
        )
        self.assertEqual(
            catalog_flag_url(country_code="BRA"),
            "https://media.api-sports.io/flags/br.svg",
        )
        self.assertIsNone(catalog_flag_url(provider_country="World"))
        self.assertIsNone(catalog_flag_url(country_code="ZZZ"))
        self.assertEqual(
            catalog_flag_url(provider_country="Albania"),
            "https://media.api-sports.io/flags/al.svg",
        )
        self.assertEqual(
            catalog_flag_url(country_code="BI", provider_country="World"),
            "https://media.api-sports.io/flags/bi.svg",
        )
        self.assertEqual(
            catalog_flag_url(provider_country="Bangladesh"),
            "https://media.api-sports.io/flags/bd.svg",
        )
        for name, code in (("Andorra", "ad"), ("Angola", "ao"),
                           ("Belarus", "by"), ("Bahrain", "bh")):
            with self.subTest(flag_country=name):
                self.assertEqual(catalog_flag_url(provider_country=name),
                                 f"https://media.api-sports.io/flags/{code}.svg")
        self.assertEqual(
            catalog_flag_url(country_code="AGO", provider_country="World"),
            "https://media.api-sports.io/flags/ao.svg",
        )

    def test_sidebar_never_grows_beyond_its_grid_column(self):
        css = Path("web/static/web/home-product2.css").read_text(
            encoding="utf-8"
        )
        self.assertIn("grid-template-columns: minmax(0, 236px) minmax(0, 1fr)", css)
        self.assertIn(".p2-country .p2-country-label", css)
        self.assertIn("text-overflow: ellipsis", css)
        self.assertIn("overflow-x: hidden", css)
        self.assertIn(".p2-daily-stats .p2-day-stat", css)
