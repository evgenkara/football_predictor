"""PFL official postmatch: bounded acquisition, proof, RAW, public XI."""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from django.utils import timezone
from football.models import Match, RawMatchData, Season, Team, Tournament
from provider_data.models import (
    Provider, ProviderEntityLink, ProviderFetchRun, ProviderMatchLink,
    ProviderRawSnapshot,
)
from provider_data.services.pfl_postmatch_protocol import (
    VERSION, match_lineup_response, parse_print_protocol, verified_finished_link,
)
from provider_data.management.commands.collect_pfl_postmatch_protocols import collect
from provider_data.management.commands.project_pfl_postmatch_protocols import project


def official_print(home_score=2, away_score=1, xi=11):
    def players(prefix, count):
        given = (
            "Андрій", "Богдан", "Вадим", "Георгій", "Денис", "Євген",
            "Іван", "Максим", "Микола", "Олег", "Павло",
        )
        return "".join(
            f"<div>{i+1} {prefix} {given[i]}</div>"
            for i in range(count)
        )
    return (
        "<html><body><h1>Перша ліга</h1>"
        f"<h2>Рахунок {home_score} : {away_score}</h2>"
        "<div>«Нива»</div>"
        + players("Перший", xi)
        + "<h3>Запасні</h3>"
        + "<div>12 Резервний Олег</div>"
        + "<h3>Офіційні представники</h3>"
        + "<div>Тренер Микола</div><h2>«Чернігів»</h2>"
        + players("Другий", xi)
        + "<h3>Запасні</h3>"
        + "<div>12 Запасний Андрій</div>"
        + "<h3>Офіційні представники</h3>"
        + "<div>Тренер Володимир</div></body></html>"
    )


class PFLPostmatchTests(TestCase):
    def setUp(self):
        now = timezone.now()
        self.provider = Provider.objects.create(
            slug="pfl_official", name="PFL Official", is_enabled=False,
        )
        home = Team.objects.create(name="Нива")
        away = Team.objects.create(name="Чернігів")
        cup = Tournament.objects.create(name="Ukraine First League")
        season = Season.objects.create(tournament=cup, name="2026/27")
        ct = ContentType.objects.get_for_model(Team)
        for id_, team in (("1170", home), ("1532", away)):
            ProviderEntityLink.objects.create(
                provider=self.provider, entity_type="team",
                external_id=id_, canonical_content_type=ct,
                canonical_object_id=team.pk, decision="accepted",
                confidence=1.0, evidence={"automated_audit": True},
            )
        self.links = []
        for i in range(2):
            match = Match.objects.create(
                home_team=home, away_team=away,
                tournament=cup, season=season,
                start_timestamp=now - timedelta(days=2+i),
                status="finished", home_score=2, away_score=1,
            )
            self.links.append(ProviderMatchLink.objects.create(
                provider=self.provider, match=match,
                external_match_id=str(16210+i),
                external_home_team_id="1170",
                external_away_team_id="1532",
                source_home_score=2, source_away_score=1,
                source_kickoff=match.start_timestamp,
                is_safe=True,
                evidence={"automated_checks_passed": True},
            ))

    def test_real_print_structure_recovers_exact_two_elevens(self):
        score, sides = parse_print_protocol(official_print())
        self.assertEqual(score, (2, 1))
        self.assertEqual([len(s[0]) for s in sides], [11, 11])
        self.assertEqual([len(s[1]) for s in sides], [1, 1])
        rows = match_lineup_response(self.links[0], official_print())
        self.assertEqual(rows[0]["startXI"][0]["player"]["name"], "Перший Андрій")
        self.assertIsNone(rows[0]["startXI"][0]["player"]["id"])
        self.assertEqual(rows[1]["team"]["name"], "Чернігів")

    def test_full_source_name_and_captain_suffix_is_not_truncated(self):
        html = official_print().replace(
            "1 Перший Андрій", "1 Да Сілва Кошта Віктор Уго"
        ).replace(
            "2 Перший Богдан", "2 Перший Богдан (К)"
        ).replace(
            "12 Резервний Олег",
            "12 Александріно Де Ліма Луїс Жорже",
        )
        score, sides = parse_print_protocol(html)
        self.assertEqual(score, (2, 1))
        self.assertEqual(sides[0][0][0]["player"]["name"],
                         "Да Сілва Кошта Віктор Уго")
        self.assertEqual(sides[0][0][1]["player"]["name"], "Перший Богдан")
        self.assertEqual(sides[0][1][0]["player"]["name"],
                         "Александріно Де Ліма Луїс Жорже")
        self.assertEqual([len(sides[0][0]),len(sides[1][0])], [11, 11])

    def test_incomplete_print_and_score_drift_fail_closed(self):
        with self.assertRaises(ValueError):
            parse_print_protocol(official_print(xi=10))
        with self.assertRaises(ValueError):
            match_lineup_response(self.links[0], official_print(home_score=3))
        self.links[1].is_safe = False
        self.links[1].save(update_fields=["is_safe"])
        self.assertFalse(verified_finished_link(self.links[0]))
        with self.assertRaises(ValueError):
            match_lineup_response(self.links[0], official_print())

    def test_saved_print_projects_to_match_center_without_http(self):
        link = self.links[0]
        saved = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="lineups", phase="postmatch",
            endpoint="/game/print/" + link.external_match_id,
            external_match_id=link.external_match_id,
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(),
            collector_version=VERSION,
            payload={"html": official_print()},
        )
        with patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("No HTTP for projection"),
        ):
            outcome = project(apply=True)
        self.assertEqual(outcome["saved"], 1)
        row = RawMatchData.objects.get(
            match=link.match, provider="pfl_official", data_type="lineups",
        )
        self.assertEqual(row.data["_source"]["snapshot_id"], saved.pk)
        self.assertEqual(
            row.data["_source"]["normalizer"],
            "verified_multisource_match_center_v1",
        )
        self.assertEqual(len(row.data["response"][1]["startXI"]), 11)
        self.assertEqual(project(apply=True)["unchanged"], 1)
        self.assertEqual(RawMatchData.objects.count(), 1)
        from web.services.verified_multisource_fallback import _candidates
        public = _candidates(link.match, "lineups")
        self.assertEqual(len(public), 1)
        self.assertEqual(public[0][1], "pfl_official")
        self.assertEqual(len(public[0][2][0]["startXI"]), 11)

    def test_collector_preview_does_not_call_provider(self):
        with patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("Preview must use zero HTTP"),
        ):
            result = collect()
        self.assertEqual(result["eligible"], 2)
        self.assertEqual(result["http"], 0)
        self.assertEqual(ProviderFetchRun.objects.count(), 0)

    @patch("provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen")
    def test_provider_refusal_stops_requests_without_fake_raw(self, urlopen):
        from urllib.error import HTTPError
        urlopen.side_effect = HTTPError(
            "https://pfl.ua/game/print/16210", 403, "Forbidden", None, None,
        )
        result = collect(apply=True, max_matches=1)
        self.assertEqual(result["http"], 1)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["raw"], 0)
        self.assertEqual(ProviderFetchRun.objects.count(), 1)
        self.assertEqual(ProviderRawSnapshot.objects.count(), 0)

    def test_targeted_native_ids_never_bypass_verified_match_or_http_gates(self):
        from provider_data.management.commands.collect_pfl_postmatch_protocols import collect
        self.assertEqual(
            collect(native_match_ids=["16211"], max_matches=1)["eligible"], 1
        )
        self.assertEqual(
            collect(native_match_ids=["999999"], max_matches=1)["eligible"], 0
        )
        with self.assertRaisesRegex(ValueError, "native_match_ids"):
            collect(native_match_ids=["16210", "16210"])
        with self.assertRaisesRegex(ValueError, "native_match_ids"):
            collect(native_match_ids=["16210", "16211", "16212"])
        with self.assertRaisesRegex(ValueError, "native_match_ids"):
            collect(native_match_ids=["16210/../../other"])
        with self.assertRaisesRegex(ValueError, "native_match_ids"):
            collect(native_match_ids=["016210"])
        # Failing exact identity proof disables even explicitly requested
        # source IDs, without spending provider requests.
        self.links[1].is_safe = False
        self.links[1].save(update_fields=["is_safe"])
        with patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("No HTTP for unverified exact link"),
        ):
            report = collect(native_match_ids=["16210"], apply=True)
        self.assertEqual(report["http"], 0)
        self.assertEqual(report["raw"], 0)

    @patch("provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen")
    def test_targeted_native_id_captures_only_requested_verified_html(self, urlopen):
        class Response:
            status = 200
            def __init__(self, html):
                self.html = html
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return None
            def read(self, size):
                return self.html.encode("utf-8")
        def reply(req, timeout):
            assert "/16211" in req.full_url, req.full_url
            if "/game/print/" in req.full_url:
                return Response(official_print())
            return Response("<html><body>" + ("Official timeline " * 25) + "</body></html>")
        urlopen.side_effect = reply
        with patch("provider_data.management.commands.collect_pfl_postmatch_protocols.time.sleep"):
            result = collect(apply=True, native_match_ids=["16211"], max_matches=2)
        self.assertEqual(result["http"], 2)
        self.assertEqual(result["raw"], 2)
        self.assertEqual(result["print_validated"], 1)
        self.assertEqual(
            list(ProviderRawSnapshot.objects.values_list("external_match_id", flat=True)),
            ["16211", "16211"],
        )
        self.assertEqual(collect(native_match_ids=["16211"])["eligible"], 0)

    def test_shared_pfl_http_budget_respects_roster_collector(self):
        for i in range(39):
            ProviderFetchRun.objects.create(
                provider=self.provider, capability="player_identity",
                scope_key=f"pfl:roster:{i}",
                started_at=timezone.now(),
                request_count=1,
            )
        with patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("Shared cap prevents HTTP"),
        ):
            result = collect(apply=True)
        self.assertEqual(result["http"], 0)
        self.assertEqual(result["eligible"], 0)
        self.assertEqual(result["daily_remaining"], 1)
        self.assertEqual(ProviderRawSnapshot.objects.count(), 0)

    @patch("provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen")
    def test_collector_captures_original_print_and_index_html(self, urlopen):
        class Response:
            status = 200
            def __init__(self, html): self.html = html
            def __enter__(self): return self
            def __exit__(self, *args): return None
            def read(self, limit): return self.html.encode()
        def side_effect(req, timeout):
            if "/game/print/" in req.full_url:
                return Response(official_print())
            return Response("<html><body>" + ("Хронологія " * 20) + "</body></html>")
        urlopen.side_effect = side_effect
        with patch("provider_data.management.commands.collect_pfl_postmatch_protocols.time.sleep"):
            result = collect(apply=True, max_matches=1)
        self.assertEqual(result["http"], 2)
        self.assertEqual(result["raw"], 2)
        self.assertEqual(result["print_validated"], 1)
        self.assertEqual(ProviderRawSnapshot.objects.count(), 2)
        self.assertEqual(ProviderFetchRun.objects.count(), 2)
        self.assertEqual(
            ProviderRawSnapshot.objects.filter(
                endpoint__startswith="/game/index/", phase="postmatch",
            ).count(), 1,
        )
        self.assertEqual(collect()["http"], 0)
