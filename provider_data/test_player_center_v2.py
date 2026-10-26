"""Player Center 2.0: RAW-indexed observations -> priority delta -> public page.

No football-provider HTTP and no cross-provider/player identity inference.
"""
from django.test import TestCase
from django.utils import timezone

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
    ProviderArchiveTask,
)
from provider_data.models import Provider
from provider_data.product_delivery import (
    export_provider_batch, identity_hash, import_provider_batch,
)
from provider_data.product_models import ProviderProductEntity
from web.services.native_player_sections import player_profile


class PlayerCenterV2DeliveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = Provider.objects.create(
            slug="api_football", name="API-Football"
        )

    def add(self, kind, pid, endpoint, data):
        task = ProviderArchiveTask.objects.create(
            provider=self.provider,
            endpoint=endpoint,
            params={"id": pid},
            request_hash=f"{ProviderArchiveTask.objects.count() + 1:064x}",
        )
        receipt = ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=task, endpoint=endpoint,
            http_status=200, raw_sha256="a" * 64,
            observed_at=timezone.now(),
        )
        return ProviderArchiveEntityObservation.objects.create(
            provider=self.provider, receipt=receipt,
            entity_type=kind, external_id=str(pid),
            source_pointer="/response/0",
            observed_at=receipt.observed_at, data=data,
        )

    def test_all_career_seasons_and_absences_survive_prioritized_delivery(self):
        pid = 99321
        self.add("player", pid, "/players/profiles", {
            "player": {"id": pid, "name": "Long Career Goalkeeper"},
        })
        self.add("player_team_history", pid, "/players/teams", {
            "player_id": pid,
            "teams": [
                {"team": {"id": 501, "name": "Old FC"},
                 "seasons": [2019, 2020, 2021]},
                {"team": {"id": 502, "name": "Current FC"},
                 "seasons": [2022, 2023, 2024, 2025, 2026]},
            ],
        })
        for year, team_id, club, goals in (
            (2019, 501, "Old FC", 0),
            (2020, 501, "Old FC", 0),
            (2024, 502, "Current FC", 0),
            (2025, 502, "Current FC", 0),
            (2026, 502, "Current FC", 0),
        ):
            self.add("player", pid, "/players", {
                "player": {"id": pid, "name": "Long Career Goalkeeper"},
                "statistics": [{
                    "team": {"id": team_id, "name": club},
                    "league": {"id": 300, "name": "Verified League",
                               "season": year},
                    "games": {"appearences": 30, "minutes": 2700},
                    "goals": {"total": goals},
                }],
            })
        for begin, end, reason in (
            ("2021-01-02", "2021-01-12", "Knee injury"),
            ("2025-06-10", "2025-07-10", "Shoulder injury"),
        ):
            self.add("sidelined", pid, "/sidelined", {
                "player": {"id": pid, "name": "Long Career Goalkeeper"},
                "start": begin, "end": end, "type": reason,
            })
        self.add("injury", pid, "/injuries", {
            "player": {"id": pid, "name": "Long Career Goalkeeper"},
            "team": {"id": 502, "name": "Current FC"},
            "fixture": {"id": 988, "date": "2025-01-04T21:00:00+00:00"},
            "type": "Missing Fixture", "reason": "Ankle injury",
        })
        self.add("transfer_history", pid, "/transfers", {
            "player": {"id": pid, "name": "Long Career Goalkeeper"},
            "transfers": [{
                "date": "2022-08-04", "type": "Free",
                "teams": {
                    "out": {"id": 501, "name": "Old FC"},
                    "in": {"id": 502, "name": "Current FC"},
                },
            }],
        })
        # Same shared observation table, but not eligible for player priority.
        self.add("team", 501, "/teams", {
            "team": {"id": 501, "name": "Old FC"}
        })

        player_delta = export_provider_batch(after_id=0, player_only=True)
        self.assertEqual(len(player_delta["rows"]), 11)
        self.assertTrue(all(
            r["provider_slug"] == "api_football" and r["entity_type"] != "team"
            for r in player_delta["rows"]
        ))
        self.assertEqual(import_provider_batch(player_delta)["created"], 11)

        profile = player_profile(pid)
        self.assertIsNotNone(profile)
        career = profile["career_by_season"]
        self.assertEqual(sorted({x["season"] for x in career}), list(range(2019, 2027)))
        self.assertEqual(len(career), 8)
        self.assertEqual(
            next(x for x in career if x["season"] == 2021)["appearances"], None
        )
        self.assertEqual(
            next(x for x in career if x["season"] == 2026)["appearances"], 30
        )
        self.assertEqual(len(profile["sidelined_reports"]), 2)
        self.assertEqual(profile["sidelined_reports"][0]["reason"], "Shoulder injury")
        self.assertEqual(profile["injury_reports"][0]["date"], "2025-01-04T21:00:00+00:00")
        self.assertEqual(profile["injury_reports"][0]["date_display"], "04.01.2025")
        self.assertEqual(profile["transfers"][0]["date_display"], "04.08.2022")

        response = self.client.get(f"/player/{pid}/")
        self.assertEqual(response.status_code, 200)
        for piece in ("2019", "2026", "04.01.2025", "10.06.2025",
                      "04.08.2022", "Old FC", "Current FC"):
            self.assertContains(response, piece)

        # The general cursor is independent and remains lossless. Replaying
        # already-delivered player facts must not create duplicate entities.
        normal_delta = export_provider_batch(after_id=0)
        self.assertEqual(len(normal_delta["rows"]), 12)
        import_provider_batch(normal_delta)
        self.assertEqual(
            ProviderProductEntity.objects.filter(provider_slug="api_football").count(),
            12,
        )
        self.assertEqual(import_provider_batch(player_delta)["created"], 0)

    def test_distinct_sidelined_periods_have_distinct_native_identity_hash(self):
        one = {"player": {"id": 9}, "start": "2024-01-01",
               "end": "2024-01-10", "type": "Injury"}
        other = {**one, "start": "2025-01-01"}
        same = dict(one)
        self.assertNotEqual(
            identity_hash("api_football", "sidelined", 9, "/sidelined", one),
            identity_hash("api_football", "sidelined", 9, "/sidelined", other),
        )
        self.assertEqual(
            identity_hash("api_football", "sidelined", 9, "/sidelined", one),
            identity_hash("api_football", "sidelined", 9, "/sidelined", same),
        )

    def test_invalid_injury_date_cannot_be_replaced_with_receipt_date(self):
        self.add("player", 17, "/players/profiles", {
            "player": {"id": 17, "name": "Known Player"},
        })
        self.add("injury", 17, "/injuries", {
            "player": {"id": 17, "name": "Known Player"},
            "fixture": {"id": 66, "date": "not-a-date"},
            "reason": "Missing",
        })
        import_provider_batch(export_provider_batch(after_id=0, player_only=True))
        profile = player_profile(17)
        self.assertEqual(profile["injury_reports"][0]["date_display"], "—")
        page = self.client.get("/player/17/")
        self.assertContains(page, "—")
        self.assertNotContains(page, "not-a-date")

    def test_players_seasons_expands_full_source_confirmed_years_and_validates_owner(self):
        from provider_data.archive_plan import expand
        task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint="/players/seasons",
            params={"player": 782},
            request_hash="f" * 64,
        )
        seasons = list(range(2004, 2027))
        payload = {
            "parameters": {"player": "782"},
            "response": seasons + ["2025", None, 2100],
        }
        expand(self.provider, task, payload)
        tasks = ProviderArchiveTask.objects.filter(
            provider=self.provider, endpoint="/players",
        )
        self.assertEqual(tasks.count(), len(seasons))
        self.assertEqual(
            set(tasks.values_list("params__season", flat=True)),
            set(seasons),
        )
        self.assertTrue(all(t.priority == 48 for t in tasks))
        expand(self.provider, task, payload)
        self.assertEqual(tasks.count(), len(seasons))

        task_bad = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint="/players/seasons",
            params={"player": 999},
            request_hash="e" * 64,
        )
        expand(self.provider, task_bad, payload)
        self.assertFalse(tasks.filter(params__id=999).exists())

    def test_older_seasons_and_biography_survive_six_hundred_match_cards(self):
        # A busy player can accumulate >600 independently delivered match
        # cards. Those cards must never evict already published /players
        # seasons or an older authoritative /players/profiles biography.
        from datetime import timedelta

        pid = 882991
        old = timezone.now() - timedelta(days=365)
        rows = []

        def fact(sequence, endpoint, data, observed):
            return ProviderProductEntity(
                identity_hash=f"{sequence:064x}",
                provider_slug="api_football", entity_type="player",
                external_id=str(pid), source_endpoint=endpoint,
                source_pointer="/response/0",
                source_observation_id=sequence,
                source_receipt_id=sequence,
                observed_at=observed, raw_sha256="a" * 64,
                data=data,
            )

        rows.append(fact(1, "/players/profiles", {
            "player": {
                "id": pid, "name": "Long Career Active Player",
                "birth": {"date": "1992-07-01"},
            },
        }, old))
        for sequence, year, appearances in (
            (2, 2015, 22), (3, 2026, 31),
        ):
            rows.append(fact(sequence, "/players", {
                "player": {"id": pid, "name": "Long Career Active Player"},
                "statistics": [{
                    "team": {"id": 123, "name": "Example FC"},
                    "league": {"id": 42, "name": "Division", "season": year},
                    "games": {"appearences": appearances,
                              "minutes": appearances * 90},
                    "goals": {"total": 4},
                }],
            }, old + timedelta(days=sequence)))
        for i in range(620):
            rows.append(fact(i + 4, "/fixtures/players", {
                "player": {"id": pid, "name": "Long Career Active Player"},
            }, timezone.now() + timedelta(seconds=i)))
        ProviderProductEntity.objects.bulk_create(rows, batch_size=200)

        result = player_profile(pid)
        self.assertIsNotNone(result)
        self.assertEqual(result["player"]["birth_date"], "1992-07-01")
        self.assertEqual(
            {row["season"] for row in result["career_by_season"]},
            {2015, 2026},
        )
        self.assertEqual(result["latest_season"]["season"], 2026)
        self.assertEqual(
            next(row for row in result["career_by_season"]
                 if row["season"] == 2015)["appearances"],
            22,
        )
        page = self.client.get(f"/player/{pid}/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "2015")
        self.assertContains(page, "2026")

    def test_goalkeeper_saves_and_conceded_are_real_season_totals(self):
        pid = 781
        self.add("player", pid, "/players", {
            "player": {"id": pid, "name": "Season Keeper"},
            "statistics": [
                {"team": {"id": 50, "name": "Keeper FC"},
                 "league": {"id": 21, "season": 2026, "name": "League"},
                 "games": {"appearences": 18, "minutes": 1620},
                 "goals": {"saves": 70, "conceded": 14}},
                {"team": {"id": 50, "name": "Keeper FC"},
                 "league": {"id": 22, "season": 2026, "name": "Cup"},
                 "games": {"appearences": 4, "minutes": 360},
                 "goals": {"saves": 12, "conceded": 3}},
            ],
        })
        import_provider_batch(export_provider_batch(after_id=0, player_only=True))
        row = player_profile(pid)["career_by_season"][0]
        self.assertEqual(row["saves"], 82)
        self.assertEqual(row["conceded"], 17)
        self.assertIsNone(row["goals"])
        response = self.client.get(f"/player/{pid}/")
        self.assertContains(response, "82")
        self.assertContains(response, "17")
