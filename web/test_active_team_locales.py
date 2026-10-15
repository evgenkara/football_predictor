"""Active football-name expansion must never invent club identities."""
import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from web.management.commands.expand_active_team_locales import (
    _derive_squad, _parents, build_active_locale_delivery,
)
from web.templatetags.entity_names import _team_id_catalog


class ActiveTeamLocaleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tournament = Tournament.objects.create(name="Test League", country_code="DE")
        cls.season = Season.objects.create(tournament=cls.tournament, name="2026")
        cls.parent = Team.objects.create(
            pk=106, name="Hamburger SV", country_code="DE", gender="M"
        )
        cls.u21 = Team.objects.create(
            name="Hamburger SV U21", country_code="DE", gender="M"
        )
        cls.women = Team.objects.create(
            name="Hamburger SV Women", country_code="DE", gender="W"
        )
        cls.wrong_country = Team.objects.create(
            name="Hamburger SV U19", country_code="US", gender="M"
        )
        cls.unknown = Team.objects.create(
            name="Unlisted Football Town 903", country_code="DE"
        )
        when = timezone.now() + timedelta(days=3)
        for home, away in (
            (cls.u21, cls.women),
            (cls.parent, cls.unknown),
            (cls.wrong_country, cls.u21),
        ):
            Match.objects.create(
                home_team=home, away_team=away,
                tournament=cls.tournament, season=cls.season,
                start_timestamp=when, status="scheduled",
            )
        cls.inactive = Team.objects.create(
            name="Unlisted Nonplaying Club", country_code="DE"
        )

    def test_exact_parent_squads_use_standard_football_suffix(self):
        parents = _parents()
        self.assertEqual(_derive_squad(self.u21, parents)["ru"], "Гамбург U21")
        self.assertEqual(_derive_squad(self.u21, parents)["uk"], "Гамбург U21")
        self.assertEqual(_derive_squad(self.women, parents)["ru"], "Гамбург Ж")
        self.assertEqual(_derive_squad(self.women, parents)["uk"], "Гамбург Ж")

    def test_wrong_country_and_unknown_parent_never_auto_translate(self):
        parents = _parents()
        self.assertIsNone(_derive_squad(self.wrong_country, parents))
        self.assertIsNone(_derive_squad(self.unknown, parents))
        male = Team(name="Hamburger SV W", country_code="DE", gender="M")
        self.assertIsNone(_derive_squad(male, parents))

    def test_prioritizes_only_teams_in_active_fixture_window(self):
        data = build_active_locale_delivery()
        self.assertEqual(data["summary"]["fixtures"], 3)
        self.assertEqual(data["summary"]["active_teams"], 5)
        self.assertEqual(data["summary"]["derived"], 2)
        ids = {row["team_id"] for row in data["priority_teams"]}
        self.assertNotIn(self.inactive.pk, ids)
        self.assertIn(self.unknown.pk, ids)
        # The new manifest deliberately preserves all 718 original
        # production translations. A test DB may reuse their integer PKs,
        # so assert NEW additions, not absence from the full manifest.
        published = _team_id_catalog()
        additions = {
            row["team_id"]: row
            for row in data["new_manifest"]["teams"]
            if row["team_id"] not in published
        }
        self.assertEqual(additions[self.women.pk]["ru"], "Гамбург Ж")
        self.assertEqual(additions[self.u21.pk]["ru"], "Гамбург U21")
        self.assertNotIn(self.wrong_country.pk, additions)
        self.assertNotIn(self.unknown.pk, additions)

        active = {row["team_id"]: row for row in data["priority_teams"]}
        self.assertEqual(active[self.wrong_country.pk]["status"], "identity_conflict")
        self.assertIsNone(active[self.wrong_country.pk]["proposed"])
        self.assertEqual(
            published[self.wrong_country.pk]["canonical_name"], "Real Madrid"
        )
        self.assertEqual(
            data["summary"]["identity_conflict"], 2
        )

    def test_management_command_export_and_approved_manifest_are_read_only(self):
        existing_teams = Team.objects.count()
        existing_matches = Match.objects.count()
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "priority.json.gz"
            manifest = Path(tmp) / "next.json"
            call_command(
                "expand_active_team_locales",
                export=str(out), manifest=str(manifest),
            )
            import gzip
            with gzip.open(out, "rt", encoding="utf-8") as f:
                report = json.load(f)
            approved = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["derived"], 2)
            self.assertEqual(len(approved["teams"]), len(_team_id_catalog()) + 2)
        self.assertEqual(Team.objects.count(), existing_teams)
        self.assertEqual(Match.objects.count(), existing_matches)
