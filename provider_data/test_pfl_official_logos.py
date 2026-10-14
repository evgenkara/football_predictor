"""Official PFL crest offline projection and schema-v5 end-to-end regression."""
from copy import deepcopy
from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from provider_data.models import (Provider, ProviderEntityLink,
                                  ProviderMatchLink, ProviderRawSnapshot)
from provider_data.management.commands.project_pfl_official_logos import project
from predictions.services.product_sync import (
    PFL_LOGO_FIELDS, _import_public_pfl_logos, _public_pfl_logo_rows,
    build_product_payload,
)
from web.services.media import team_logo_url, trusted_pfl_team_logo
from web.services.team_center import team_logo


class OfficialPflTeamLogoTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.provider = Provider.objects.create(
            slug="pfl_official", name="PFL", is_enabled=False
        )
        self.home = Team.objects.create(name="Inhulets")
        self.away = Team.objects.create(name="UCSA")
        tournament = Tournament.objects.create(name="Ukraine First League")
        season = Season.objects.create(tournament=tournament, name="2026/27")
        self.matches = []
        for i in range(2):
            m = Match.objects.create(
                home_team=self.home, away_team=self.away, status="scheduled",
                tournament=tournament, season=season,
                start_timestamp=self.now + timedelta(days=i + 1),
            )
            self.matches.append(m)
            ProviderMatchLink.objects.create(
                provider=self.provider, match=m,
                external_match_id=str(83000 + i),
                external_home_team_id="1007",
                external_away_team_id="1557",
                source_kickoff=m.start_timestamp,
                is_safe=True, evidence={"automated_checks_passed": True},
            )
        self.link = ProviderEntityLink.objects.create(
            provider=self.provider, entity_type="team",
            external_id="1007", external_name="Інгулець",
            canonical_content_type=ContentType.objects.get_for_model(Team),
            canonical_object_id=self.home.pk,
            decision="accepted", confidence=1.0,
            evidence={"automated_audit": True},
        )
        self.rows = [
            {"teamId": native, "logo": f"https://pfl.ua/upload/tv/1/{native}.png",
             "team": name}
            for native, name in (
                (1007, "ІНГУЛЕЦЬ"), (1557, "ЮКСА"), (1532, "ЧЕРНІГІВ"),
                (1534, "ВІКТОРІЯ"), (1493, "МЕТАЛІСТ"),
            )
        ]
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="standings",
            endpoint="/standing-json-tv/1", request_key="official:1",
            semantic_status="success", http_status=200,
            payload=self.rows, fetched_at=self.now,
        )

    def test_offline_project_identity_and_v5_delivery(self):
        preview = project()
        self.assertEqual(preview["http"], 0)
        self.assertEqual(preview["source_logos"], 5)
        self.assertEqual(preview["matched"], 1)
        self.assertEqual(project(apply=True)["updated"], 1)
        self.home.refresh_from_db()
        self.assertEqual(
            team_logo(self.home), "https://pfl.ua/upload/tv/1/1007.png"
        )
        exported = _public_pfl_logo_rows(
            Match.objects.filter(pk__in=[m.pk for m in self.matches])
        )
        self.assertEqual(len(exported), 1)
        self.assertEqual(exported[0]["external_team_id"], "1007")
        self.home.raw_data = {}
        self.home.save(update_fields=["raw_data"])
        section = {"fields": PFL_LOGO_FIELDS, "rows": exported}
        self.assertEqual(_import_public_pfl_logos(section)["updated"], 1)
        self.home.refresh_from_db()
        self.assertEqual(
            team_logo(self.home), "https://pfl.ua/upload/tv/1/1007.png"
        )
        self.assertEqual(_import_public_pfl_logos(section)["unchanged"], 1)

    def test_reject_mismatched_group_native_or_host(self):
        self.assertEqual(project(apply=True)["updated"], 1)
        self.home.refresh_from_db()
        raw = dict(self.home.raw_data)
        logo = raw["pfl_official_logo"]
        for wrong in (
            "https://other.example/upload/tv/1/1007.png",
            "https://pfl.ua/upload/tv/2a/1007.png",
            "https://pfl.ua/upload/tv/1/1557.png",
            "http://pfl.ua/upload/tv/1/1007.png",
        ):
            data = deepcopy(raw)
            data["pfl_official_logo"]["url"] = wrong
            self.assertIsNone(trusted_pfl_team_logo(data))
        bad_section = {"fields": PFL_LOGO_FIELDS, "rows": [
            {"team_id": self.home.pk, "provider": "pfl_official",
             "external_team_id": "1007",
             "group": "2a", "logo_url": logo["url"],
             "captured_at": logo["captured_at"]},
        ]}
        from django.core.exceptions import ValidationError
        with self.assertRaises(RuntimeError):
            _import_public_pfl_logos(bad_section)

    def test_uncorroborated_identity_does_not_project(self):
        self.link.evidence = {}
        self.link.save(update_fields=["evidence"])
        self.assertEqual(project(apply=True)["updated"], 0)
        self.assertIsNone(team_logo(self.home))

    def test_validated_pfl_preferred_to_unverified_api(self):
        project(apply=True)
        self.home.refresh_from_db()
        self.assertEqual(
            team_logo_url("900999", team_id=self.home.pk,
                          pfl_raw_data=self.home.raw_data),
            "https://pfl.ua/upload/tv/1/1007.png",
        )

    def test_absent_logo_section_keeps_backward_compatible_live_delta(self):
        self.assertEqual(_import_public_pfl_logos(None)["source"], 0)

    def test_atlet_kyiv_official_club_page_crest_roundtrip(self):
        # The PFL 2B standings list team=1577 with a TV-logo path,
        # but the real club profile /team/view/1577 has another PNG.
        for link in ProviderMatchLink.objects.filter(
            provider=self.provider
        ):
            link.external_away_team_id = "1577"
            link.save(update_fields=["external_away_team_id"])
        ProviderEntityLink.objects.create(
            provider=self.provider,
            entity_type="team", external_id="1577",
            external_name="Атлет (Київ)",
            canonical_content_type=ContentType.objects.get_for_model(Team),
            canonical_object_id=self.away.pk,
            decision="accepted", confidence=1.0,
            evidence={"automated_audit": True},
        )
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="standings",
            endpoint="/standing-json-tv/2b",
            semantic_status="success", fetched_at=self.now,
            payload=[
                {"teamId": i, "logo": f"https://pfl.ua/upload/tv/2b/{i}.png"}
                for i in (1577, 1600, 1601, 1602, 1603)
            ],
        )
        official = (
            "https://pfl.ua/uploads/2507/"
            "iOcb2Z6mZGlM0TkexcqdWZBuPPXwWTCq.png"
        )
        result = project(apply=True)
        self.assertEqual(result["matched"], 2)
        self.away.refresh_from_db()
        self.assertEqual(
            self.away.raw_data["pfl_official_logo"]["url"], official
        )
        self.assertEqual(
            self.away.raw_data["pfl_official_logo"]["source"],
            "/team/view/1577",
        )
        self.assertEqual(team_logo(self.away), official)
        exported = _public_pfl_logo_rows(
            Match.objects.filter(pk__in=[m.pk for m in self.matches])
        )
        targeted = [r for r in exported if r["team_id"] == self.away.pk]
        self.assertEqual(len(targeted), 1)
        self.assertEqual(targeted[0]["logo_url"], official)
        self.away.raw_data = {}
        self.away.save(update_fields=["raw_data"])
        self.assertEqual(_import_public_pfl_logos({
            "fields": PFL_LOGO_FIELDS,
            "rows": exported,
        })["updated"], 1)
        self.away.refresh_from_db()
        self.assertEqual(team_logo(self.away), official)
        for row in (
            {**targeted[0], "group": "2a"},
            {**targeted[0], "external_team_id": "1578"},
            {**targeted[0], "logo_url": official + "?spoof=1"},
        ):
            with self.assertRaises(RuntimeError):
                _import_public_pfl_logos({
                    "fields": PFL_LOGO_FIELDS, "rows": [row],
                })

    def test_atlet_logo_survives_full_sync_without_matches_in_window(self):
        # This is the exact production failure: Atletico has a verified
        # official crest, but no upcoming fixture within the full-sync window.
        for link in ProviderMatchLink.objects.filter(provider=self.provider):
            link.external_away_team_id = "1577"
            link.save(update_fields=["external_away_team_id"])
        ProviderEntityLink.objects.create(
            provider=self.provider, entity_type="team",
            external_id="1577", external_name="Атлет (Київ)",
            canonical_content_type=ContentType.objects.get_for_model(Team),
            canonical_object_id=self.away.pk,
            decision="accepted", confidence=1.0,
            evidence={"automated_audit": True},
        )
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="standings",
            endpoint="/standing-json-tv/2b", semantic_status="success",
            fetched_at=self.now,
            payload=[
                {"teamId": native,
                 "logo": f"https://pfl.ua/upload/tv/2b/{native}.png"}
                for native in (1577, 1600, 1601, 1602, 1603)
            ],
        )
        self.assertEqual(project(apply=True)["matched"], 2)

        for match in self.matches:
            match.start_timestamp = self.now + timedelta(days=50)
            match.save(update_fields=["start_timestamp"])
        excluded_team = Team.objects.create(name="Outside Product Universe")

        payload = build_product_payload(
            now=self.now, past_days=3, future_days=14,
        )
        sections = payload["sections"]
        self.assertEqual(sections["football.Match"]["rows"], [])
        self.assertEqual(sections["football.RawMatchData"]["rows"], [])
        team_ids = {row["id"] for row in sections["football.Team"]["rows"]}
        self.assertIn(self.away.pk, team_ids)
        self.assertIn(self.home.pk, team_ids)
        self.assertNotIn(excluded_team.pk, team_ids)
        # Team raw provider data must not leak into public product export.
        self.assertNotIn("raw_data", sections["football.Team"]["fields"])

        logos = sections["web.TeamLogo"]["rows"]
        atlet = [r for r in logos if r["external_team_id"] == "1577"]
        self.assertEqual(len(atlet), 1)
        self.assertEqual(atlet[0]["team_id"], self.away.pk)
        self.assertEqual(
            atlet[0]["logo_url"],
            "https://pfl.ua/uploads/2507/"
            "iOcb2Z6mZGlM0TkexcqdWZBuPPXwWTCq.png",
        )
        self.assertEqual(
            _import_public_pfl_logos({
                "fields": PFL_LOGO_FIELDS, "rows": atlet,
            })["source"], 1,
        )

    def test_both_second_league_groups_supported(self):
        from provider_data.management.commands.project_pfl_official_logos import (
            GROUPS,
        )
        self.assertEqual(GROUPS, ("1", "2a", "2b"))
