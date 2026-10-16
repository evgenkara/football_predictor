"""Two public PFL A/B table GETs are bounded, identity-verified and append-only."""
import io
import json
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from provider_data.models import Provider, ProviderRawSnapshot


class FakeResponse:
    status = 200

    def __init__(self, body):
        self.buffer = io.BytesIO(body)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.buffer.close()

    def read(self, size=-1):
        return self.buffer.read(size)


class PFLSecondStandingsRefreshTests(TestCase):
    def setUp(self):
        self.provider = Provider.objects.create(
            slug="pfl_official", name="PFL Official",
            source_kind="official", is_enabled=False,
        )
        self.names = {
            "2a": ("БРАЦЛАВ", "ДНІСТЕР", "НИВА", "ПОДІЛЛЯ", "ВІЛЬХІВЦІ",
                   "САМБІР-НИВА-2", "СКАЛА 1911", "ДІНАЗ", "РУХ"),
            "2b": ("КАРБОН", "ТРОСТЯНЕЦЬ", "АВАНГАРД", "АТЛЕТ", "ПОЛТАВА-2",
                   "РЕБЕЛ", "ОЛЕКСАНДРІЯ-2", "МЕТАЛУРГ", "ПЕНУЕЛ"),
        }
        self.tables = {}
        for group in ("2a", "2b"):
            rows = []
            for position, name in enumerate(self.names[group], start=1):
                team_id = 900000 + (0 if group == "2a" else 100) + position
                wins = 9 - position
                rows.append({
                    "teamId": team_id,
                    "position": str(position),
                    "team": name,
                    "logo": f"https://pfl.ua/upload/tv/{group}/{team_id}.png",
                    "matches": "8",
                    "wins": str(wins),
                    "draws": 0,
                    "losses": 8 - wins,
                    "goalsFor": wins + 3,
                    "goalsAgainst": 11 - position,
                    "goalDiff": (wins + 3) - (11 - position),
                    "points": wins * 3,
                })
            self.tables[group] = rows

    def _source(self, request, *, timeout):
        path = request.full_url.rsplit("/", 1)[-1]
        return FakeResponse(json.dumps(self.tables[path], ensure_ascii=False).encode())

    def test_only_two_public_gets_and_validated_stored_pair(self):
        calls = []
        def fetch(request, *, timeout):
            calls.append((request.full_url, timeout))
            return self._source(request, timeout=timeout)

        with patch("urllib.request.urlopen", side_effect=fetch):
            call_command("refresh_pfl_second_standings", apply=True)
            self.assertEqual(ProviderRawSnapshot.objects.count(), 2)
            call_command("refresh_pfl_second_standings", apply=True)
        self.assertEqual(ProviderRawSnapshot.objects.count(), 2)
        self.assertEqual(len(calls), 4)
        self.assertEqual([call[0] for call in calls[:2]], [
            "https://pfl.ua/standing-json-tv/2a",
            "https://pfl.ua/standing-json-tv/2b",
        ])
        self.assertTrue(all(x[1] == 12 for x in calls))
        self.assertEqual(set(ProviderRawSnapshot.objects.values_list("endpoint", flat=True)),
                         {"/standing-json-tv/2a", "/standing-json-tv/2b"})
        self.assertTrue(all(s.http_status == 200 and len(s.payload) == 9
                            for s in ProviderRawSnapshot.objects.all()))

    def test_bad_group_never_leaves_half_a_snapshot(self):
        self.tables["2b"][4]["team"] = "INVALID CLUB"
        with patch("urllib.request.urlopen", side_effect=self._source):
            with self.assertRaises(CommandError):
                call_command("refresh_pfl_second_standings", apply=True)
        self.assertEqual(ProviderRawSnapshot.objects.count(), 0)

    def test_bad_numeric_stats_do_not_modify_database(self):
        self.tables["2a"][0]["matches"] = 999
        with patch("urllib.request.urlopen", side_effect=self._source):
            with self.assertRaises(CommandError):
                call_command("refresh_pfl_second_standings", apply=True)
        self.assertEqual(ProviderRawSnapshot.objects.count(), 0)

    def test_enabled_source_fails_closed_before_network(self):
        self.provider.is_enabled = True
        self.provider.save(update_fields=["is_enabled"])
        with patch("urllib.request.urlopen") as http:
            with self.assertRaises(CommandError):
                call_command("refresh_pfl_second_standings", apply=True)
            http.assert_not_called()

    def test_default_invocation_uses_zero_requests(self):
        with patch("urllib.request.urlopen") as http:
            call_command("refresh_pfl_second_standings")
            http.assert_not_called()
        self.assertEqual(ProviderRawSnapshot.objects.count(), 0)
