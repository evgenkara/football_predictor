"""Real public player, club and match views over delivered JSON; HTTP=0."""
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import ExternalTeamId, Match, Season, Team, Tournament
from provider_data.product_delivery import identity_hash
from provider_data.product_models import ProviderProductEntity
from web.services.native_player_sections import (
    player_profile, published_player_ids, player_url,
    team_native_activity,
)
from web.services.provider_product_enrichment import match_period_scores
from web.services.team_center import build_team_center, team_url
from web.services.match_center import _add_verified_player_links


class NativeFootballProductTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = Team.objects.create(name="Verified Club", slug="verified-club")
        cls.other = Team.objects.create(name="Other Club", slug="other-club")
        cls.tournament = Tournament.objects.create(name="Verified League")
        cls.season = Season.objects.create(
            tournament=cls.tournament, name="2026/27",
        )
        cls.match = Match.objects.create(
            home_team=cls.team, away_team=cls.other,
            tournament=cls.tournament, season=cls.season,
            start_timestamp=timezone.now(), status="finished",
            home_score=2, away_score=1,
        )
        ExternalTeamId.objects.create(
            team=cls.team, provider="api_football", external_id="501",
        )

    def add(self, kind, pid, endpoint, data, *,
            provider="api_football", model="", cid=None):
        return ProviderProductEntity.objects.create(
            identity_hash=identity_hash(provider, kind, pid, endpoint),
            provider_slug=provider, entity_type=kind, external_id=str(pid),
            source_endpoint=endpoint, source_pointer="/response/0",
            source_observation_id=101, source_receipt_id=101,
            observed_at=timezone.now(), raw_sha256="a" * 64,
            data=data, canonical_model=model, canonical_id=cid,
        )

    def create_player_sources(self):
        self.add("team", 501, "/teams", {
            "team": {"id": 501, "name": "Verified Club", "national": False},
        })
        self.add("player", 701, "/players/profiles", {
            "player": {"id": 701, "name": "Verified Player",
                       "nationality": "Ukraine", "height": "182 cm",
                       "weight": "76 kg", "age": 25},
        })
        self.add("player", 701, "/players", {
            "player": {"id": 701, "name": "Verified Player"},
            "statistics": [{
                "team": {"id": 501, "name": "Verified Club"},
                "league": {"id": 300, "name": "Verified League", "season": 2026},
                "games": {"appearences": 20, "minutes": 1500},
                "goals": {"total": 6, "assists": 3},
                "cards": {"yellow": 1},
            }],
        })
        self.add("transfer_history", 701, "/transfers", {
            "player": {"id": 701, "name": "Verified Player"},
            "transfers": [{
                "date": "2026-08-12", "type": "Free",
                "teams": {
                    "out": {"id": 499, "name": "Prior FC"},
                    "in": {"id": 501, "name": "Verified Club"},
                },
            }],
        })
        self.add("injury", 701, "/injuries", {
            "player": {"id": 701, "name": "Verified Player"},
            "team": {"id": 501, "name": "Verified Club"},
            "fixture": {"id": 802, "date": "2026-10-04"},
            "type": "Missing Fixture", "reason": "Knee problem",
        })

    def test_short_player_url_is_canonical_old_url_redirects_permanently(self):
        self.create_player_sources()
        canonical = "/player/701/"
        old = "/players/api-football/701/"
        self.assertEqual(player_url(701), canonical)
        self.assertEqual(
            reverse("web:native-player", kwargs={"player_id": 701}),
            canonical,
        )
        page = self.client.get(canonical, secure=True)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Verified Player")
        self.assertContains(page, "pc-season-summary")
        from web.templatetags.seo import _absolute
        self.assertContains(page, _absolute(canonical))
        response = self.client.get(old, secure=True)
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], canonical)
        self.assertEqual(self.client.get(canonical, secure=True).status_code, 200)
        # Android clients keep their documented /api/v1/players endpoint.
        self.assertEqual(
            self.client.get(
                reverse("api_v1:native-player-detail", args=(701,)),
                secure=True,
            ).status_code, 200,
        )

    def test_player_detail_html_and_android_json(self):
        self.create_player_sources()
        profile = player_profile(701)
        self.assertEqual(profile["player"]["name"], "Verified Player")
        self.assertEqual(profile["player"]["height"], "182 cm")
        self.assertEqual(profile["statistics"][0]["goals"], 6)
        self.assertEqual(profile["statistics"][0]["assists"], 3)
        self.assertEqual(profile["transfers"][0]["to_team"], "Verified Club")
        self.assertEqual(profile["injury_reports"][0]["date"], "2026-10-04")

        html = self.client.get(player_url(701))
        self.assertEqual(html.status_code, 200)
        self.assertContains(html, "Verified Player")
        self.assertContains(html, "Prior FC")
        self.assertContains(html, "Knee problem")

        api = self.client.get(reverse("api_v1:native-player-detail", args=(701,)))
        self.assertEqual(api.status_code, 200)
        data = api.json()
        self.assertEqual(data["source"], "api_football")
        self.assertEqual(data["player"]["id"], 701)
        self.assertEqual(data["statistics"][0]["minutes"], 1500)

    def test_player_center_three_locales_without_provider_branding(self):
        from django.utils.translation import override
        self.create_player_sources()
        expected = {
            "ru": ("Профиль игрока", "Статистика по сезонам",
                   "История переходов", "Зарегистрированные травмы", "КК"),
            "uk": ("Профіль гравця", "Статистика за сезонами",
                   "Історія переходів", "Зареєстровані травми", "ЧК"),
            "en": ("Player profile", "Season statistics",
                   "Transfer history", "Recorded injuries", "RC"),
        }
        for lang, terms in expected.items():
            with self.subTest(language=lang), override(lang):
                page = self.client.get(
                    player_url(701), HTTP_ACCEPT_LANGUAGE=lang,
                )
                self.assertEqual(page.status_code, 200)
                self.assertContains(page, f'<html lang="{lang}">')
                self.assertContains(
                    page, f"<title>Verified Player — {terms[0]} | Magicscore</title>",
                )
                self.assertContains(page, "pc-season-summary")
                self.assertNotContains(page, "API-FOOTBALL")
                self.assertNotContains(page, "API-Football")
                for term in terms:
                    self.assertContains(page, term)

    def test_player_profile_flag_and_localized_career_clubs(self):
        from django.utils.translation import override
        self.add("team", 529, "/teams", {
            "team": {"id": 529, "name": "Barcelona", "national": False},
        })
        self.add("player", 7401, "/players/profiles", {
            "player": {"id": 7401, "name": "Verified Footballer",
                       "nationality": "Ukraine"},
        })
        self.add("player", 7401, "/players", {
            "player": {"id": 7401, "name": "Verified Footballer"},
            "statistics": [{
                "team": {"id": 529, "name": "Barcelona"},
                "league": {"id": 140, "name": "La Liga", "season": 2026},
                "games": {"appearences": 15, "minutes": 1200},
            }],
        })
        context = player_profile(7401)
        self.assertEqual(context["player"]["nationality_flag"], "🇺🇦")
        with override("ru"):
            page = self.client.get(
                player_url(7401), HTTP_ACCEPT_LANGUAGE="ru",
            )
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "🇺🇦")
            self.assertContains(page, "Барселона")
            self.assertContains(page, "Ла Лига")
        with override("uk"):
            page = self.client.get(
                player_url(7401), HTTP_ACCEPT_LANGUAGE="uk",
            )
            self.assertContains(page, "Ла Ліга")
        with override("en"):
            page = self.client.get(
                player_url(7401), HTTP_ACCEPT_LANGUAGE="en",
            )
            self.assertContains(page, "Barcelona")

    def test_saved_native_team_roster_populates_club_with_player_links(self):
        players = [
            {"id": 701 + idx, "name": f"Registered {idx}",
             "number": idx + 1, "position": "Defender"}
            for idx in range(12)
        ]
        self.add("team_squad", 501, "/players/squads", {
            "team": {"id": 501, "name": "Verified Club"},
            "players": players,
        })
        for person in players:
            self.add("player", person["id"], "/players/squads", person)

        center = build_team_center(self.team)
        self.assertEqual(center["squad_source"], "api_football")
        self.assertTrue(center["squad_is_registered"])
        self.assertEqual(len(center["squad"]), 12)
        self.assertEqual(
            next(p for p in center["squad"] if p["id"] == 701)["profile_url"],
            "/player/701/",
        )
        page = self.client.get(team_url(self.team) + "?tab=lineups")
        self.assertContains(page, "/player/701/")
        self.assertContains(page, "Registered 0")

    def test_saved_roster_requires_exact_native_team_id(self):
        self.add("team_squad", 501, "/players/squads", {
            "team": {"id": 502, "name": "Verified Club"},
            "players": [
                {"id": 701 + idx, "name": f"Untrusted {idx}"}
                for idx in range(12)
            ],
        })
        center = build_team_center(self.team)
        self.assertEqual(center["squad"], [])
        self.assertFalse(center["squad_is_registered"])

    def test_archived_match_lineup_fills_club_and_profile_links(self):
        self.add("player", 701, "/players/profiles", {
            "player": {"id": 701, "name": "Verified Player"},
        })
        self.add("match_lineups", 8111, "/fixtures/lineups", {
            "fixture_id": 8111,
            "response": [
                {"team": {"id": 501, "name": "Verified Club"},
                 "formation": "4-3-3",
                 "startXI": [{"player": {
                     "id": 701, "name": "Verified Player",
                     "number": 9, "pos": "F", "grid": "1:1",
                 }}],
                 "substitutes": []},
                {"team": {"id": 999, "name": "Other Club"},
                 "startXI": [], "substitutes": []},
            ],
        }, model="football.match", cid=self.match.pk)
        center = build_team_center(self.team)
        self.assertEqual(center["squad_source"], "match_history")
        self.assertFalse(center["squad_is_registered"])
        self.assertEqual(center["squad"][0]["profile_url"], "/player/701/")
        self.assertEqual(center["squad"][0]["starts"], 1)
        page = self.client.get(team_url(self.team) + "?tab=lineups")
        self.assertContains(page, "/player/701/")

    def test_saved_match_details_fill_empty_canonical_raw_without_live_regression(self):
        from datetime import timedelta
        from football.models import RawMatchData
        from web.services.match_center import _latest_raw, _response

        raw = RawMatchData.objects.create(
            match=self.match, provider="api_football",
            data_type="event", data={"response": []},
        )
        # New archived observation is more recent and linked to this match.
        row = self.add("match_event", 8111, "/fixtures/events", {
            "fixture_id": 8111,
            "response": [{"type": "Goal", "time": {"elapsed": 17}}],
        }, model="football.match", cid=self.match.pk)
        row.observed_at = timezone.now() + timedelta(seconds=5)
        row.save(update_fields=["observed_at"])
        self.assertEqual(_response(_latest_raw(self.match, "event")),
                         row.data["response"])
        # Canonical nonempty LIVE response is never replaced by archive.
        raw.data = {"response": [{"type": "Goal", "time": {"elapsed": 18}}]}
        raw.save(update_fields=["data"])
        self.assertEqual(_response(_latest_raw(self.match, "event")),
                         raw.data["response"])
        # Empty LIVE reads can reuse recent saved events, but not stale ones.
        self.match.status = "live"
        self.match.save(update_fields=["status"])
        raw.data = {"response": []}
        raw.save(update_fields=["data"])
        row.observed_at = timezone.now() - timedelta(minutes=25)
        row.save(update_fields=["observed_at"])
        self.assertEqual(_response(_latest_raw(self.match, "event")), [])
        row.observed_at = timezone.now() - timedelta(minutes=5)
        row.save(update_fields=["observed_at"])
        self.assertEqual(_response(_latest_raw(self.match, "event")),
                         row.data["response"])

    def test_saved_leaderboard_player_without_full_profile_is_public(self):
        self.add("player", 788, "/players/topscorers", {
            "player": {"id": 788, "name": "Leaderboard Player",
                       "nationality": "Ukraine"},
            "statistics": [{
                "league": {"id": 301, "season": 2026},
                "goals": {"total": 7},
            }],
        })
        self.assertEqual(published_player_ids([788]), {"788"})
        person = player_profile(788)
        self.assertEqual(person["player"]["name"], "Leaderboard Player")
        # Leaderboard stats are partial and must not masquerade as complete
        # yearly career totals without a saved /players season snapshot.
        self.assertEqual(person["career_by_season"], [])
        self.assertEqual(self.client.get(player_url(788)).status_code, 200)

    def test_squad_only_player_has_real_profile_and_team_link(self):
        self.add("player", 702, "/players/squads", {
            "id": 702, "name": "Squad Only Player",
            "age": 23, "number": 17, "position": "Defender",
            "nationality": "Ukraine",
        })
        self.assertEqual(published_player_ids([702, 999]), {"702"})
        profile = player_profile(702)
        self.assertEqual(profile["player"]["name"], "Squad Only Player")
        self.assertEqual(profile["player"]["number"], 17)
        self.assertEqual(profile["player"]["position"], "Defender")
        self.assertEqual(profile["player"]["nationality_flag"], "🇺🇦")
        self.assertEqual(profile["statistics"], [])
        self.assertEqual(self.client.get(player_url(702)).status_code, 200)
        response = self.client.get(
            reverse("api_v1:native-player-detail", args=(702,))
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["player"]["id"], 702)

        # The canonical club roster already has this exact API player ID.
        self.team.raw_data = {
            "api_football_current_squad": {
                "team_api_id": "501",
                "captured_at": timezone.now().isoformat(),
                "players": [
                    {"id": pid, "name": "Squad Only Player" if pid == 702
                     else f"Member {pid}", "number": i,
                     "position": "Defender"}
                    for i, pid in enumerate(range(701, 712), 1)
                ],
            },
        }
        self.team.save(update_fields=["raw_data"])
        center = build_team_center(self.team)
        self.assertEqual(
            next(p for p in center["squad"] if p["id"] == 702)["profile_url"],
            player_url(702),
        )
        # The squad is rendered only on the lineups tab, not the default
        # recent-matches tab.
        self.assertContains(
            self.client.get(team_url(self.team) + "?tab=lineups"),
            player_url(702),
        )

        # This exact native player can also be opened from a real API
        # match lineup, not only from a registered team squad.
        lineup = {
            "home_lineup": {
                "api_player_ids": True,
                "start": [{"id": 702, "name": "Squad Only Player"}],
                "subs": [],
            },
            "away_lineup": {"api_player_ids": False, "start": [], "subs": []},
            "player_ratings": {"home": [], "away": []},
            "shared_pitch_players": [],
        }
        populated = _add_verified_player_links(lineup)
        self.assertEqual(
            populated["home_lineup"]["start"][0]["profile_url"],
            player_url(702),
        )

    def test_squad_only_provider_native_id_is_not_misidentified(self):
        self.add("player", 704, "/players/squads", {
            "id": 999, "name": "Wrong ID",
        })
        self.add("player", 705, "/players/squads", {
            "id": 705, "name": "Untrusted BSD",
        }, provider="bsd_football")
        self.assertEqual(published_player_ids([704, 705]), set())
        self.assertEqual(self.client.get(player_url(704)).status_code, 404)
        self.assertEqual(self.client.get(player_url(705)).status_code, 404)

    def test_detailed_profile_is_preferred_to_squad_fallback(self):
        self.add("player", 706, "/players/profiles", {
            "player": {"id": 706, "name": "Detailed Identity",
                       "nationality": "Spain"},
        })
        self.add("player", 706, "/players/squads", {
            "id": 706, "name": "Wrong Older Display Name",
            "position": "Midfielder", "number": 10,
        })
        profile = player_profile(706)
        self.assertEqual(profile["player"]["name"], "Detailed Identity")
        self.assertEqual(profile["player"]["position"], "Midfielder")
        self.assertEqual(profile["player"]["number"], 10)

    def test_missing_player_returns_404_not_empty_fabrication(self):
        self.assertEqual(
            self.client.get(reverse("api_v1:native-player-detail", args=(999,))).status_code,
            404,
        )
        self.assertEqual(self.client.get(player_url(999)).status_code, 404)
        self.assertIsNone(player_profile(999))

    def test_external_provider_id_not_a_player_match(self):
        self.add("player", 701, "/players/profiles", {
            "player": {"id": 701, "name": "BSD Player"},
        }, provider="bsd_football")
        self.assertIsNone(player_profile(701))
        self.assertEqual(published_player_ids([701]), set())

    def test_mismatched_native_identity_not_public(self):
        self.add("player", 701, "/players/profiles", {
            "player": {"id": 702, "name": "Wrong Player"},
        })
        self.assertIsNone(player_profile(701))
        self.assertEqual(published_player_ids([701]), set())

    def test_verified_official_roster_links_to_existing_profile(self):
        self.create_player_sources()
        self.team.raw_data = {
            "api_football_current_squad": {
                "team_api_id": "501",
                "captured_at": timezone.now().isoformat(),
                "players": [{
                    "id": pid, "name": "Verified Player" if pid == 701
                    else "Member %d" % pid,
                    "number": i, "position": "Midfielder",
                } for i, pid in enumerate(range(701, 712), 1)],
            },
        }
        self.team.save(update_fields=["raw_data"])
        center = build_team_center(self.team)
        self.assertEqual(center["squad_source"], "api_football")
        first = next(p for p in center["squad"] if p["id"] == 701)
        self.assertEqual(first["profile_url"], player_url(701))
        self.assertNotIn(
            "profile_url",
            next(p for p in center["squad"] if p["id"] == 702),
        )
        page = self.client.get(team_url(self.team) + "?tab=lineups")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, player_url(701))

    def test_club_activity_coach_transfers_and_dated_injuries(self):
        self.create_player_sources()
        self.add("coach", 5010, "/coachs", {
            "id": 5010, "name": "Coach One",
            "team": {"id": 501, "name": "Verified Club"},
        })
        result = team_native_activity(
            self.team, [{"id": 701, "name": "Verified Player"}],
            "api_football",
        )
        self.assertEqual(result["coaches"][0]["name"], "Coach One")
        self.assertEqual(result["transfers"][0]["player_name"], "Verified Player")
        self.assertEqual(result["injury_reports"][0]["reason"], "Knee problem")
        self.assertEqual(result["injury_reports"][0]["date"], "2026-10-04")
        self.assertEqual(
            team_native_activity(self.other, [{"id": 701}], "api_football"),
            {"coaches": [], "transfers": [], "injury_reports": []},
        )
        self.assertEqual(
            team_native_activity(self.team, [{"id": 701}], "bsd_football")["transfers"],
            [],
        )

    def test_club_history_tab_and_android_activity_are_real(self):
        self.create_player_sources()
        self.add("coach", 5010, "/coachs", {
            "id": 5010, "name": "Coach One",
            "team": {"id": 501, "name": "Verified Club"},
        })
        self.team.raw_data = {
            "api_football_current_squad": {
                "team_api_id": "501",
                "captured_at": timezone.now().isoformat(),
                "players": [
                    {"id": pid, "name": "Member %d" % pid,
                     "number": i, "position": "Midfielder"}
                    for i, pid in enumerate(range(701, 712), 1)
                ],
            },
        }
        self.team.save(update_fields=["raw_data"])

        html = self.client.get(team_url(self.team) + "?tab=details")
        self.assertEqual(html.status_code, 200)
        self.assertContains(html, "Coach One")
        self.assertContains(html, "Prior FC")
        self.assertContains(html, "Knee problem")
        self.assertContains(html, "Member 701")
        self.assertContains(html, player_url(701))

        api = self.client.get(
            reverse("api_v1:team-detail", args=(self.team.pk,))
        )
        self.assertEqual(api.status_code, 200)
        self.assertEqual(
            api.json()["native_activity"]["coaches"][0]["name"],
            "Coach One",
        )
        old = self.client.get(
            reverse("api_v1:team-detail", args=(self.other.pk,))
        )
        self.assertEqual(old.status_code, 200)
        self.assertNotIn("native_activity", old.json())

    def test_match_period_scores_exact_canonical_only(self):
        self.add("match", 9001, "/fixtures", {
            "fixture": {"id": 9001},
            "score": {"halftime": {"home": 1, "away": 0},
                      "penalty": {"home": None, "away": None}},
        }, model="football.match", cid=self.match.pk)
        self.assertEqual(
            match_period_scores(self.match)["halftime"], {"home": 1, "away": 0},
        )
        self.assertNotIn("penalty", match_period_scores(self.match))

        api = self.client.get(reverse("api_v1:match-detail", args=(self.match.pk,)))
        self.assertEqual(api.status_code, 200)
        self.assertEqual(
            api.json()["sections"]["period_scores"]["halftime"],
            {"home": 1, "away": 0},
        )
        html = self.client.get(reverse("web:match-detail", args=(self.match.pk,)))
        self.assertEqual(html.status_code, 200)
        self.assertContains(html, "1 : 0")

    def test_mismatched_fixture_not_disclosed(self):
        self.add("match", 9001, "/fixtures", {
            "fixture": {"id": 9002},
            "score": {"halftime": {"home": 2, "away": 2}},
        }, model="football.match", cid=self.match.pk)
        self.assertEqual(match_period_scores(self.match), {})
        api = self.client.get(reverse("api_v1:match-detail", args=(self.match.pk,)))
        self.assertEqual(
            set(api.json()["sections"]),
            {"statistics", "lineups", "events", "h2h", "standings"},
        )


    def test_rich_profile_biography_rating_season_and_career(self):
        self.add("transfer_history", 701, "/transfers", {
            "player": {"id": 701, "name": "Verified Player"},
            "transfers": [{"date": "2026-08-12", "type": "Free",
                           "teams": {"out": {"id": 499, "name": "Prior FC"},
                                     "in": {"id": 501, "name": "Verified Club"}}}],
        })
        self.add("player", 701, "/players/profiles", {
            "player": {"id": 701, "name": "Verified Player",
                       "birth": {"date": "2000-04-03", "place": "Kyiv",
                                 "country": "Ukraine"},
                       "photo": "https://media.api-sports.io/football/players/701.png"},
        })
        # A newer stats observation still must not override a verified profile.
        self.add("player", 701, "/players", {
            "player": {"id": 701, "name": "Verified Player"},
            "statistics": [{
                "team": {"id": 501, "name": "Verified Club"},
                "league": {"id": 300, "name": "Verified League", "season": 2026},
                "games": {"appearences": 20, "minutes": 1500,
                          "position": "Midfielder", "number": 8, "rating": "7.34"},
                "goals": {"total": 6, "assists": 3},
                "passes": {"total": 823, "key": 31, "accuracy": "81"},
                "shots": {"total": 27, "on": 12},
                "cards": {"yellow": 1, "red": 0},
                "tackles": {"total": 41, "interceptions": 19},
            }],
        })
        profile = player_profile(701)
        player = profile["player"]
        self.assertEqual(player["birth_date"], "2000-04-03")
        self.assertEqual(player["birth_place"], "Kyiv")
        self.assertEqual(player["position"], "Midfielder")
        self.assertEqual(player["number"], 8)
        self.assertEqual(player["photo"],
                         "https://media.api-sports.io/football/players/701.png")
        self.assertEqual(profile["statistics"][0]["rating"], 7.34)
        self.assertEqual(profile["statistics"][0]["passes_key"], 31)
        self.assertEqual(profile["statistics"][0]["tackles_total"], 41)
        self.assertIn("Prior FC", [x["name"] for x in profile["career_clubs"]])
        page = self.client.get(player_url(701))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Kyiv")
        # RU pages localize decimal separators and position names.
        # Keep the Android JSON contract source-native and numeric.
        self.assertContains(page, "7,34")
        self.assertContains(page, "Полузащитник")
        api = self.client.get(reverse("api_v1:native-player-detail", args=(701,)))
        self.assertEqual(api.json()["statistics"][0]["rating"], 7.34)
        self.assertEqual(api.json()["player"]["position"], "Midfielder")

    def test_official_player_teams_expand_career_without_inventing_season_stats(self):
        for tid, name in ((501, "Verified Club"), (777, "Previous FC")):
            self.add("team", tid, "/teams", {
                "team": {"id": tid, "name": name, "national": False},
            })
        self.add("player", 7101, "/players/profiles", {
            "player": {"id": 7101, "name": "Career Winger"},
        })
        self.add("player", 7101, "/players", {
            "player": {"id": 7101, "name": "Career Winger"},
            "statistics": [{
                "team": {"id": 501, "name": "Verified Club"},
                "league": {"id": 300, "name": "Verified League", "season": 2026},
                "games": {"appearences": 24, "minutes": 1800},
                "goals": {"total": 8, "assists": 6},
                "cards": {"yellow": 2, "red": 0},
                "shots": {"total": 30, "on": 12},
                "passes": {"key": 19, "accuracy": "84%"},
                "tackles": {"total": 8, "interceptions": 3},
            }],
        })
        self.add("player_team_history", 7101, "/players/teams", {
            "player_id": 7101,
            "teams": [
                {"team": {"id": 501, "name": "Verified Club"},
                 "seasons": [2024, 2025, 2026, 2026]},
                {"team": {"id": 777, "name": "Previous FC"},
                 "seasons": [2022, 2023]},
            ],
        })
        self.add("injury", 7101, "/injuries", {
            "player": {"id": 7101, "name": "Career Winger"},
            "team": {"id": 501, "name": "Verified Club"},
            "fixture": {"id": 5511, "date": "2026-09-15"},
            "type": "Missing Fixture", "reason": "Hamstring problem",
        })
        self.add("sidelined", 7101, "/sidelined", {
            "player": {"id": 7101, "name": "Career Winger"},
            "type": "Knee injury", "start": "2024-10-01", "end": "2024-11-21",
        })
        self.add("player_trophies", 7101, "/trophies", {
            "player_id": 7101,
            "trophies": [
                {"league": "Verified Cup", "country": "Ukraine",
                 "season": "2025", "place": "Winner"},
            ],
        })
        self.add("transfer_history", 7101, "/transfers", {
            "player": {"id": 7101, "name": "Career Winger"},
            "transfers": [{
                "date": "2024-07-21", "type": "Free",
                "teams": {
                    "out": {"id": 777, "name": "Previous FC"},
                    "in": {"id": 501, "name": "Verified Club"},
                },
            }],
        })
        profile = player_profile(7101)
        career = profile["career_by_season"]
        self.assertEqual(len(career), 5)
        official_2026 = next(
            row for row in career
            if row["season"] == 2026 and row["team_id"] == "501"
        )
        self.assertFalse(official_2026["is_history_only"])
        self.assertEqual(official_2026["appearances"], 24)
        self.assertEqual(official_2026["minutes"], 1800)
        self.assertEqual(official_2026["goals"], 8)

        old_season = next(
            row for row in career if row["season"] == 2024
            and row["team_id"] == "501"
        )
        self.assertTrue(old_season["is_history_only"])
        self.assertIsNone(old_season["appearances"])
        self.assertIsNone(old_season["goals"])
        self.assertIsNone(old_season["minutes"])
        self.assertEqual(len(profile["sidelined_reports"]), 1)
        self.assertEqual(profile["trophies"][0]["place"], "Winner")
        self.assertEqual(profile["transfers"][0]["from_team_id"], 777)

        page = self.client.get(player_url(7101))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "2022")
        self.assertContains(page, "2026")
        self.assertContains(page, "pc-competition-metrics")
        self.assertContains(page, "pc-trophies")
        self.assertContains(page, "Knee injury")
        self.assertContains(page, "Hamstring problem")
        self.assertContains(page, "Verified Cup")
        api = self.client.get(reverse("api_v1:native-player-detail", args=(7101,)))
        self.assertEqual(api.status_code, 200)
        self.assertEqual(api.json()["career_by_season"][0]["season"], 2026)
        self.assertEqual(api.json()["sidelined_reports"][0]["reason"], "Knee injury")
        self.assertEqual(api.json()["trophies"][0]["league"], "Verified Cup")

    def test_official_national_team_history_uses_verified_same_provider_team_id(self):
        self.add("player", 7103, "/players/profiles", {
            "player": {"id": 7103, "name": "International Winger"},
        })
        self.add("player_team_history", 7103, "/players/teams", {
            "player_id": 7103,
            "teams": [{
                "team": {"id": 880, "name": "National XI"},
                "seasons": [2025, 2026],
            }],
        })
        self.add("team", 880, "/teams", {
            "team": {"id": 880, "name": "National XI", "national": True},
        })
        profile = player_profile(7103)
        self.assertEqual(len(profile["career_table"]["national"]), 2)
        self.assertFalse(profile["career_table"]["clubs"])
        self.assertEqual(profile["career_table"]["national"][0]["period"], "2026")
        self.assertIsNone(profile["career_table"]["national"][0]["goals"])

    def test_neymar_276_mixed_provider_career_has_separate_verified_tabs(self):
        # The supplied API-Football response is ordered national-first,
        # but classification MUST depend on exact native ID, never order.
        pid = 276
        self.add("player", pid, "/players/profiles", {
            "player": {"id": pid, "name": "Neymar Jr"},
        })
        self.add("player_team_history", pid, "/players/teams", {
            "player_id": pid,
            "teams": [
                {"team": {"id": 6, "name": "Brazil"},
                 "seasons": [2026, 2023, 2022, 2021, 2019, 2018,
                             2017, 2016, 2015, 2014, 2013, 2012, 2011, 2010]},
                {"team": {"id": 2932, "name": "Al-Hilal Saudi FC"},
                 "seasons": [2024, 2023]},
                {"team": {"id": 85, "name": "Paris Saint Germain"},
                 "seasons": [2022, 2021, 2020, 2019, 2018, 2017]},
                {"team": {"id": 529, "name": "Barcelona"},
                 "seasons": [2016, 2015, 2014, 2013]},
                {"team": {"id": 10171, "name": "Brazil U23"},
                 "seasons": [2016, 2012]},
                {"team": {"id": 128, "name": "Santos"},
                 "seasons": [2012, 2011, 2010, 2009]},
                {"team": {"id": 16200, "name": "Brazil U20"},
                 "seasons": [2011]},
                {"team": {"id": 12502, "name": "Brazil U17"},
                 "seasons": [2009]},
            ],
        })
        self.add("player", pid, "/players", {
            "player": {"id": pid, "name": "Neymar Jr"},
            "statistics": [
                {"team": {"id": 6, "name": "Brazil"},
                 "league": {"id": 1, "name": "World Cup", "season": 2026},
                 "games": {"appearences": 2, "minutes": 180},
                 "goals": {"total": 3}},
                {"team": {"id": 85, "name": "Paris Saint Germain"},
                 "league": {"id": 61, "name": "Ligue 1", "season": 2022},
                 "games": {"appearences": 15},
                 "goals": {"total": 12}},
            ],
        })
        for team_id, name in (
            (2932, "Al-Hilal Saudi FC"),
            (85, "Paris Saint Germain"),
            (529, "Barcelona"),
            (128, "Santos"),
        ):
            self.add("team", team_id, "/teams", {
                "team": {"id": team_id, "name": name, "national": False},
            })
        result = player_profile(pid)
        clubs = result["career_table"]["clubs"]
        national = result["career_table"]["national"]
        self.assertEqual({x["team_id"] for x in clubs},
                         {"2932", "85", "529", "128"})
        self.assertEqual({x["team_id"] for x in national},
                         {"6", "10171", "16200", "12502"})
        self.assertFalse(result["career_table"]["unclassified"])
        self.assertEqual(len(clubs), 16)
        self.assertEqual(len(national), 18)
        brazil = next(row for row in national
                      if row["team_id"] == "6" and row["period"] == "2026")
        self.assertEqual(brazil["appearances"], 2)
        self.assertEqual(brazil["goals"], 3)
        paris = next(row for row in clubs
                     if row["team_id"] == "85" and row["period"] == "2022")
        self.assertEqual(paris["goals"], 12)
        # The snapshot is the most recent observed season, not the most
        # recent *club* season. In this fixture Brazil 2026 is newer than
        # Paris Saint Germain 2022; club/national career tabs stay separate.
        self.assertEqual(result["latest_season"]["team_id"], 6)
        self.assertEqual(result["latest_season"]["season"], 2026)
        page = self.client.get(player_url(pid))
        self.assertContains(page, 'id="pc-career-national"')
        self.assertContains(page, 'id="pc-career-clubs"')

    def test_club_only_profile_hides_national_tab_without_inventing_career(self):
        pid = 7105
        self.add("player", pid, "/players/profiles", {
            "player": {"id": pid, "name": "Domestic Midfielder"},
        })
        self.add("player_team_history", pid, "/players/teams", {
            "player_id": pid,
            "teams": [{"team": {"id": 511, "name": "Domestic FC"},
                       "seasons": [2024, 2025, 2026]}],
        })
        self.add("team", 511, "/teams", {
            "team": {"id": 511, "name": "Domestic FC", "national": False},
        })
        result = player_profile(pid)
        self.assertEqual(len(result["career_table"]["clubs"]), 3)
        self.assertFalse(result["career_table"]["national"])
        page = self.client.get(player_url(pid))
        self.assertContains(page, 'id="pc-career-clubs"')
        self.assertNotContains(page, 'id="pc-career-national"')

    def test_unknown_team_type_is_neither_club_nor_national_until_confirmed(self):
        pid = 7106
        self.add("player", pid, "/players/profiles", {
            "player": {"id": pid, "name": "Unclassified International"},
        })
        self.add("player_team_history", pid, "/players/teams", {
            "player_id": pid,
            "teams": [{"team": {"id": 999777, "name": "Unknown Team"},
                       "seasons": [2026]}],
        })
        result = player_profile(pid)
        self.assertFalse(result["career_table"]["clubs"])
        self.assertFalse(result["career_table"]["national"])
        self.assertEqual(len(result["career_table"]["unclassified"]), 1)
        page = self.client.get(player_url(pid))
        self.assertContains(page, "Unknown Team")
        self.assertNotContains(page, 'id="pc-career-national"')

    def test_team_history_does_not_accept_foreign_native_player_identity(self):
        self.add("player", 7102, "/players/profiles", {
            "player": {"id": 7102, "name": "Real Forward"},
        })
        self.add("player_team_history", 7102, "/players/teams", {
            "player_id": 9999,
            "teams": [{"team": {"id": 501, "name": "Wrong Club"},
                       "seasons": [2020, 2021]}],
        })
        self.add("player_trophies", 7102, "/trophies", {
            "player_id": 9999,
            "trophies": [{"league": "Wrong Cup",
                         "season": "2020", "place": "Winner"}],
        })
        profile = player_profile(7102)
        self.assertEqual(profile["career_by_season"], [])
        self.assertEqual(profile["trophies"], [])
        self.assertEqual(profile["career_clubs"], [])
        self.assertNotContains(self.client.get(player_url(7102)), "Wrong Club")

    def test_long_career_across_distinct_archive_season_snapshots(self):
        # A player with many past season/competition observations must not be
        # truncated at the previous 48-stat outer-loop limit.
        for offset in range(2):
            seasons = []
            for idx in range(35):
                position = offset * 35 + idx
                seasons.append({
                    "team": {"id": 501, "name": "Verified Club"},
                    "league": {
                        "id": 300 + position % 5,
                        "name": "Competition " + str(position % 5),
                        "season": 2010 + position // 5,
                    },
                    "games": {"appearences": 2},
                    "goals": {"total": 1},
                })
            data = {
                "player": {"id": 9702, "name": "Long Career"},
                "statistics": seasons,
            }
            ProviderProductEntity.objects.create(
                identity_hash=identity_hash(
                    "api_football", "player", 9702, "/players", data=data
                ),
                provider_slug="api_football", entity_type="player",
                external_id="9702", source_endpoint="/players",
                source_pointer="/response/0",
                source_observation_id=110 + offset,
                source_receipt_id=110 + offset,
                observed_at=timezone.now(), raw_sha256="a" * 64,
                data=data,
            )
        profile = player_profile(9702)
        self.assertEqual(len(profile["statistics"]), 70)
        self.assertEqual(len(profile["career_by_season"]), 14)
        self.assertEqual(sum(row["goals"] for row in profile["career_by_season"]), 70)

    def test_career_table_one_row_per_year_and_club_across_competitions(self):
        for tid, name in ((501, "Verified Club"), (777, "Prior FC")):
            self.add("team", tid, "/teams", {
                "team": {"id": tid, "name": name, "national": False},
            })
        self.add("player", 9701, "/players/profiles", {
            "player": {"id": 9701, "name": "Career Example"},
        })
        self.add("player", 9701, "/players", {
            "player": {"id": 9701, "name": "Career Example"},
            "statistics": [
                {
                    "team": {"id": 501, "name": "Verified Club"},
                    "league": {"id": 300, "name": "League", "season": 2026},
                    "games": {"appearences": 20},
                    "goals": {"total": 7, "assists": 4},
                    "cards": {"yellow": 2, "red": 0},
                },
                {
                    "team": {"id": 501, "name": "Verified Club"},
                    "league": {"id": 301, "name": "Cup", "season": 2026},
                    "games": {"appearences": 4},
                    "goals": {"total": 1, "assists": 2},
                    "cards": {"yellow": 1, "red": 0},
                },
                # The same club/competition repeated by the API in another
                # archived response must not double count in the career rollup.
                {
                    "team": {"id": 501, "name": "Verified Club"},
                    "league": {"id": 300, "name": "League", "season": 2026},
                    "games": {"appearences": 20},
                    "goals": {"total": 7, "assists": 4},
                },
                {
                    "team": {"id": 777, "name": "Prior FC"},
                    "league": {"id": 300, "name": "League", "season": 2026},
                    "games": {"appearences": 2},
                    "goals": {"total": 0, "assists": 0},
                },
                {
                    "team": {"id": 777, "name": "Prior FC"},
                    "league": {"id": 300, "name": "League", "season": 2025},
                    "games": {"appearences": 28},
                    "goals": {"total": 10},
                    "cards": {"yellow": 3, "red": 1},
                },
            ],
        })
        profile = player_profile(9701)
        career = profile["career_by_season"]
        self.assertEqual(len(career), 3)
        combined = next(x for x in career if x["season"] == 2026
                        and x["team_id"] == "501")
        self.assertEqual(combined["appearances"], 24)
        self.assertEqual(combined["goals"], 8)
        self.assertEqual(combined["assists"], 6)
        self.assertEqual(combined["yellow_cards"], 3)
        self.assertEqual(combined["red_cards"], 0)
        self.assertTrue(combined["team_logo"])
        self.assertEqual(len(combined["competitions"]), 2)
        previous = next(x for x in career if x["season"] == 2025)
        self.assertIsNone(previous["assists"])  # unknown is not zero
        self.assertEqual(previous["red_cards"], 1)

        page = self.client.get(player_url(9701))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "pc-season-summary")
        self.assertContains(page, "pc-season-team")
        self.assertContains(page, "Prior FC")
        api = self.client.get(reverse("api_v1:native-player-detail", args=(9701,)))
        self.assertEqual(api.status_code, 200)

    def test_rejects_forged_player_biography_and_invalid_rating(self):
        self.add("player", 701, "/players/profiles", {
            "player": {"id": 702, "name": "Wrong ID",
                       "birth": {"date": "2000-01-01"}},
        })
        self.assertIsNone(player_profile(701))
        self.add("player", 702, "/players", {
            "player": {"id": 702, "name": "Real Player",
                       "birth": {"date": "2055-01-01"},
                       "photo": "https://example.org/evil.png"},
            "statistics": [{
                "team": {"id": 501, "name": "Verified Club"},
                "league": {"id": 300, "name": "Verified League", "season": 2026},
                "games": {"rating": "nan", "position": "Forward"},
            }],
        })
        profile = player_profile(702)
        self.assertEqual(profile["player"]["birth_date"], "")
        self.assertEqual(profile["player"]["photo"],
                         "https://media.api-sports.io/football/players/702.png")
        self.assertIsNone(profile["statistics"][0]["rating"])


    def test_match_links_require_verified_provider_and_real_profile(self):
        self.add("player", 701, "/players/profiles", {
            "player": {"id": 701, "name": "Verified Player"},
        })
        center = {
            "home_lineup": {
                "api_player_ids": True, "start": [{"id": 701, "name": "Verified Player"}],
                "subs": [{"id": 999, "name": "Missing Profile"}],
            },
            "away_lineup": {
                "api_player_ids": False, "start": [{"id": 701, "name": "Other Provider"}],
                "subs": [],
            },
            "shared_pitch_players": [
                {"side": "home", "id": 701},
                {"side": "away", "id": 701},
            ],
            "player_ratings": {
                "home": [{"id": 701, "name": "Verified Player"}],
                "away": [{"id": 999, "name": "Missing Profile"}],
            },
        }
        result = _add_verified_player_links(center)
        url = player_url(701)
        self.assertEqual(result["home_lineup"]["start"][0]["profile_url"], url)
        self.assertNotIn("profile_url", result["home_lineup"]["subs"][0])
        self.assertNotIn("profile_url", result["away_lineup"]["start"][0])
        self.assertEqual(result["shared_pitch_players"][0]["profile_url"], url)
        self.assertNotIn("profile_url", result["shared_pitch_players"][1])
        self.assertEqual(result["player_ratings"]["home"][0]["profile_url"], url)
        self.assertNotIn("profile_url", result["player_ratings"]["away"][0])


class SyncedPlayerCardsProductTests(TestCase):
    """Legacy verified product data on VPS produces player pages without API."""

    @classmethod
    def setUpTestData(cls):
        from datetime import timedelta

        cls.home = Team.objects.create(name="Native Home", slug="native-home")
        cls.away = Team.objects.create(name="Native Away", slug="native-away")
        ExternalTeamId.objects.create(
            team=cls.home, provider="api_football", external_id="501",
        )
        ExternalTeamId.objects.create(
            team=cls.away, provider="api_football", external_id="502",
        )
        league = Tournament.objects.create(name="Real League")
        season = Season.objects.create(tournament=league, name="2026/27")
        cls.match = Match.objects.create(
            home_team=cls.home, away_team=cls.away,
            tournament=league, season=season, status="finished",
            start_timestamp=timezone.now() - timedelta(days=2),
        )

    def test_existing_public_v5_roster_and_match_xi_create_live_player_pages(self):
        from football.models import RawMatchData
        from web.services.synced_player_cards import backfill_synced_player_cards

        self.home.raw_data = {
            "api_football_current_squad": {
                "team_api_id": 501,
                "captured_at": timezone.now().isoformat(),
                "players": [
                    {"id": 711, "name": "Registered Real Player",
                     "nationality": "Ukraine", "number": 9},
                ],
            },
        }
        self.home.save(update_fields=["raw_data"])
        RawMatchData.objects.create(
            provider="api_football", match=self.match, data_type="lineups",
            data={"response": [
                {"team": {"id": 501}, "startXI": [
                    {"player": {"id": 712, "name": "Matchday Real Player",
                                "number": 5, "pos": "D"}},
                ]},
                {"team": {"id": 502}, "startXI": []},
            ]},
        )

        counts = backfill_synced_player_cards(apply=False)
        self.assertEqual(counts["roster_cards"], 1)
        self.assertEqual(counts["fixture_cards"], 1)
        self.assertFalse(ProviderProductEntity.objects.exists())

        result = backfill_synced_player_cards(apply=True)
        self.assertEqual(result["written"], 2)
        self.assertEqual(published_player_ids([711, 712]), {"711", "712"})
        self.assertEqual(self.client.get(player_url(711)).status_code, 200)
        self.assertEqual(self.client.get(player_url(712)).status_code, 200)
        self.assertEqual(player_profile(711)["player"]["nationality"], "Ukraine")
        self.assertEqual(player_profile(712)["player"]["number"], 5)
        self.assertEqual(player_profile(712)["career_by_season"], [])
        rows = ProviderProductEntity.objects.order_by("source_endpoint")
        self.assertEqual(rows.count(), 2)
        self.assertTrue(all(row.source_receipt_id == 0 for row in rows))
        self.assertTrue(all(row.raw_sha256 for row in rows))
        self.assertEqual(backfill_synced_player_cards(apply=True)["written"], 0)

    def test_reject_mismatched_team_and_foreign_provider_fixture_ids(self):
        from football.models import RawMatchData
        from web.services.synced_player_cards import backfill_synced_player_cards

        self.home.raw_data = {
            "api_football_current_squad": {
                "team_api_id": 100010,  # not the verified club ID
                "captured_at": timezone.now().isoformat(),
                "players": [{"id": 711, "name": "Unverified Roster"}],
            },
        }
        self.home.save(update_fields=["raw_data"])
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="players",
            data={"response": [{
                "team": {"id": 100010}, "players": [
                    {"player": {"id": 712, "name": "Foreign Player"}},
                ],
            }]},
        )
        result = backfill_synced_player_cards(apply=True)
        self.assertEqual(result["written"], 0)
        self.assertFalse(ProviderProductEntity.objects.exists())
        self.assertEqual(published_player_ids([711, 712]), set())

    def test_saved_provider_biography_precedes_synced_roster_card(self):
        from web.services.synced_player_cards import backfill_synced_player_cards
        self.home.raw_data = {
            "api_football_current_squad": {
                "team_api_id": 501,
                "captured_at": timezone.now().isoformat(),
                "players": [{"id": 711, "name": "Registered Name"}],
            },
        }
        self.home.save(update_fields=["raw_data"])
        backfill_synced_player_cards(apply=True)
        ProviderProductEntity.objects.create(
            identity_hash=identity_hash(
                "api_football", "player", 711, "/players/profiles",
            ),
            provider_slug="api_football", entity_type="player",
            external_id="711", source_endpoint="/players/profiles",
            source_pointer="/response/0", source_observation_id=10,
            source_receipt_id=10, observed_at=timezone.now(),
            raw_sha256="a" * 64,
            data={"player": {"id": 711, "name": "Official Full Biography"}},
        )
        self.assertEqual(player_profile(711)["player"]["name"],
                         "Official Full Biography")

class UnifiedPlayerCareerTests(TestCase):
    """Production Player Center: no duplicate tables or invented seasons."""

    def save_player(self, pid, endpoint, payload):
        ProviderProductEntity.objects.create(
            identity_hash=identity_hash("api_football", "player", pid, endpoint),
            provider_slug="api_football", entity_type="player",
            external_id=str(pid), source_endpoint=endpoint,
            source_observation_id=1, source_receipt_id=1,
            observed_at=timezone.now(), raw_sha256="b" * 64,
            data=payload,
        )

    def test_squad_only_player_portrait_matches_match_lineup_provider_url(self):
        self.save_player(
            91234, "/players/squads",
            {"id": 91234, "name": "Lineup Portrait", "number": 16},
        )
        profile = player_profile(91234)
        url = "https://media.api-sports.io/football/players/91234.png"
        self.assertEqual(profile["player"]["photo"], url)
        response = self.client.get("/player/91234/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, url)
        self.assertContains(response, 'onerror="this.hidden=true;this.nextElementSibling.hidden=false"')

    def test_one_switchable_career_source_per_row_no_invented_seasons(self):
        from web.models import WikimediaPlayerEnrichment

        self.save_player(
            91235, "/players", {
                "player": {"id": 91235, "name": "Source Verified"},
                "statistics": [
                    {
                        "team": {"id": 501, "name": "Valencia CF"},
                        "league": {"id": 100, "name": "League", "season": 2026},
                        "games": {"appearences": 16, "minutes": 1200},
                        "goals": {"total": 3, "assists": 2},
                    },
                    {
                        "team": {"id": 501, "name": "Valencia CF"},
                        "league": {"id": 101, "name": "Cup", "season": 2026},
                        "games": {"appearences": 2},
                        "goals": {"total": 1},
                    },
                ],
            },
        )
        ProviderProductEntity.objects.create(
            identity_hash=identity_hash("api_football", "team", 501, "/teams"),
            provider_slug="api_football", entity_type="team",
            external_id="501", source_endpoint="/teams",
            source_observation_id=2, source_receipt_id=2,
            observed_at=timezone.now(), raw_sha256="c" * 64,
            data={"team": {"id": 501, "name": "Valencia CF",
                           "national": False}},
        )
        WikimediaPlayerEnrichment.objects.create(
            api_player_id=91235, wikidata_qid="Q123456", state="verified",
            data={
                "qid": "Q123456",
                "career": [
                    {
                        "name": "France national under-21 football team",
                        "names": {
                            "en": "France national under-21 football team",
                            "ru": "Молодёжная сборная Франции по футболу",
                        },
                        "from": 2011, "to": 2013, "matches": 7, "goals": 1,
                    },
                    {
                        "name": "Arsenal",
                        "names": {"en": "Arsenal", "ru": "Арсенал"},
                        "from": 2008, "to": 2018, "matches": 160, "goals": 0,
                    },
                ],
                "facts": {}, "biography": {},
            },
        )
        profile = player_profile(91235)
        self.assertEqual(len(profile["career_by_season"]), 1)
        self.assertEqual(profile["career_by_season"][0]["appearances"], 18)
        self.assertEqual(profile["career_by_season"][0]["goals"], 4)
        self.assertEqual(len(profile["career_table"]["clubs"]), 2)
        self.assertEqual(len(profile["career_table"]["national"]), 1)
        self.assertEqual(
            profile["career_table"]["national"][0]["period"], "2011–2013",
        )
        self.assertTrue(profile["career_table"]["national"][0]["is_period"])
        self.assertEqual(profile["career_table"]["national"][0]["assists"], None)
        page = self.client.get("/player/91235/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'id="pc-career-clubs"')
        self.assertContains(page, 'id="pc-career-national"')
        self.assertContains(page, "pc-season-summary", count=2)
        self.assertNotContains(page, "pc-advanced-stats")
        self.assertNotContains(page, "Клубы в карьере")
        self.assertContains(page, "Wikidata")
