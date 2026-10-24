"""PFL official timeline preference: a bounded, evidence-preserving view repair.

Source 16198's official 0:0 protocol recovered seven substitutes and
three yellow cards; primary API-Football has ten nearby incidents, with
minute/player drift. Never edit the native API-Football RawMatchData.
"""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from web.services.match_center import _select_match_event_rows, _build_events


def _event(elapsed, side, kind, player, assist=None, extra=None):
    return {
        "time": {"elapsed": elapsed, "extra": extra},
        "team": {"id": None, "name": "HOME" if side == "home" else "AWAY"},
        "player": {"id": None, "name": player},
        "assist": {"id": None, "name": assist},
        "type": "subst" if kind == "substitution" else "Card",
        "detail": "Substitution" if kind == "substitution" else "Yellow Card",
    }


class OfficialPFLEventsPriorityTests(SimpleTestCase):
    def setUp(self):
        self.match = SimpleNamespace(
            id=1505324, status="finished", home_score=0, away_score=0,
            home_team=SimpleNamespace(name="HOME"),
            away_team=SimpleNamespace(name="AWAY"),
            home_team_id=1, away_team_id=2,
        )
        self.official = [
            _event(46, "home", "substitution", "Ременяк Артур", "Синиця Олег"),
            _event(46, "home", "substitution", "Гунічев Єгор", "Ковалюк Роман"),
            _event(59, "home", "substitution", "Кисленко Сергій", "Грицак Назар"),
            _event(62, "away", "substitution", "Мисик Мар'ян", "Касарда Назар"),
            _event(62, "away", "substitution", "Борячук Андрій", "Бугай Владислав"),
            _event(63, "away", "yellow-card", "Резепов Денис"),
            _event(72, "home", "yellow-card", "Ніколишин Олександр"),
            _event(77, "home", "substitution", "Кухарук Андрій", "Малецький Павло"),
            _event(78, "away", "substitution", "Резепов Денис", "Галас Тарас"),
            _event(90, "away", "yellow-card", "Галас Тарас", extra=4),
        ]
        self.api = deepcopy(self.official)
        self.api[0]["player"]["name"] = "A. Remenyak"
        self.api[2]["time"]["elapsed"] = 60
        self.api[3]["time"]["elapsed"] = 63
        self.api[4]["time"]["elapsed"] = 63
        self.api[5]["player"]["name"] = "V. Bugaj"
        self.api[9]["player"]["name"] = ""
        self.team_ids = {}

    def choose(self, primary, official=None):
        if official is None:
            official = self.official
        with patch(
            "web.services.match_center._verified_pfl_event_rows",
            return_value=official,
        ):
            return _select_match_event_rows(self.match, primary, self.team_ids)

    def test_exact_real_match_drifts_use_official_without_mutating_primary(self):
        original = deepcopy(self.api)
        rows, source = self.choose(self.api)
        self.assertEqual(source, "pfl_official")
        self.assertEqual(rows, self.official)
        self.assertEqual(self.api, original)
        rendered = _build_events(rows, self.match, self.team_ids)
        self.assertEqual(len(rendered), 10)
        self.assertEqual(
            [(item["minute"], item["kind"], item["player"])
             for item in rendered if item["kind"] == "yellow-card"],
            [("63′", "yellow-card", "Резепов Денис"),
             ("72′", "yellow-card", "Ніколишин Олександр"),
             ("90+4′", "yellow-card", "Галас Тарас")],
        )

    def test_empty_primary_uses_saved_official(self):
        rows, source = self.choose([])
        self.assertEqual((rows, source), (self.official, "pfl_official"))

    def test_missing_official_preserves_primary(self):
        rows, source = self.choose(self.api, [])
        self.assertEqual((rows, source), (self.api, "api_football"))

    def test_more_than_one_minute_divergence_keeps_primary(self):
        conflict = deepcopy(self.api)
        conflict[2]["time"]["elapsed"] = 65
        rows, source = self.choose(conflict)
        self.assertEqual((rows, source), (conflict, "api_football"))

    def test_different_team_keeps_primary(self):
        conflict = deepcopy(self.api)
        conflict[5]["team"]["name"] = "HOME"
        rows, source = self.choose(conflict)
        self.assertEqual((rows, source), (conflict, "api_football"))

    def test_missing_event_keeps_primary(self):
        conflict = self.api[:-1]
        rows, source = self.choose(conflict)
        self.assertEqual((rows, source), (conflict, "api_football"))

    def test_goal_or_red_card_in_primary_keeps_primary(self):
        for native in ("Goal", "Card"):
            conflict = deepcopy(self.api)
            conflict[5]["type"] = native
            conflict[5]["detail"] = "Normal Goal" if native == "Goal" else "Red Card"
            rows, source = self.choose(conflict)
            self.assertEqual((rows, source), (conflict, "api_football"))

    def test_scored_verified_goal_timeline_precedes_close_api_minutes(self):
        self.match.home_score = 3
        self.match.away_score = 3
        goal_lines = [
            _event(7, "away", "goal", "Другий Андрій"),
            _event(15, "home", "goal", "Перший Андрій"),
            _event(22, "home", "goal", "Перший Богдан"),
            _event(56, "home", "goal", "Перший Вадим"),
            _event(79, "away", "goal", "Другий Богдан"),
            _event(86, "away", "goal", "Другий Вадим"),
        ]
        for event in goal_lines:
            event["type"] = "Goal"
            event["detail"] = "Normal Goal"
        goal_lines[3]["detail"] = "Penalty"
        primary = deepcopy(goal_lines)
        primary[3]["player"]["name"] = "V. Pervyi"
        primary[3]["time"]["elapsed"] = 55
        chosen, source = self.choose(primary, goal_lines)
        self.assertEqual(source, "pfl_official")
        self.assertEqual(chosen, goal_lines)
        self.assertEqual(
            [e["kind"] for e in _build_events(chosen, self.match, self.team_ids)],
            ["goal"] * 6,
        )

    def test_own_goal_and_missed_penalty_never_override(self):
        self.match.home_score = 1
        self.match.away_score = 0
        official = [_event(56, "home", "goal", "Перший Андрій")]
        official[0]["type"] = "Goal"
        official[0]["detail"] = "Penalty"
        for category in ("Own Goal", "Missed Penalty"):
            primary = deepcopy(official)
            primary[0]["detail"] = category
            chosen, source = self.choose(primary, official)
            self.assertEqual((chosen, source), (primary, "api_football"))

    def test_invalid_primary_minutes_keeps_primary(self):
        conflict = deepcopy(self.api)
        conflict[2]["time"]["elapsed"] = "60"
        rows, source = self.choose(conflict)
        self.assertEqual((rows, source), (conflict, "api_football"))
