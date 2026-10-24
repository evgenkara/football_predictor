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

    def test_v6_verified_missed_penalty_never_inflates_score_or_overrides_conflicting_api(self):
        self.match.home_score = 1
        self.match.away_score = 0
        missed = _event(45, "home", "goal", "Перший Андрій")
        missed["type"] = "Goal"
        missed["detail"] = "Missed Penalty"
        scored = _event(55, "home", "goal", "Перший Богдан")
        scored["type"] = "Goal"
        scored["detail"] = "Normal Goal"
        official = [missed, scored]
        from web.services.match_center import _event_kind
        self.assertEqual([_event_kind(r) for r in official],
                         ["missed-penalty", "goal"])
        rendered = _build_events(official, self.match, {})
        self.assertFalse(rendered[0].get("goal_score"))
        self.assertEqual(rendered[1]["goal_score"], "1:0")
        assert rendered[0]["icon"] == "✕"

        # An API timeline with a matching penalty miss and scored goal
        # can be upgraded. Unknown contradictory incidents still block.
        rows, source = self.choose([missed, scored], official)
        self.assertEqual(source, "pfl_official")
        self.assertEqual(rows, official)
        extra = deepcopy([missed, scored])
        extra.append(_event(77, "away", "yellow-card", "Другий Богдан"))
        rows, source = self.choose(extra, official)
        self.assertEqual((rows, source), (extra, "api_football"))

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

    def _real_scored_3_3_timeline(self):
        # PFL 16200, canonical 1503407, from saved official HTML:
        # 16 events incl. six goals, two yellows and eight substitutes.
        incidents = [
            (7, "away", "goal", "Коваленко Богдан"),
            (15, "home", "goal", "Савченко Роман"),
            (22, "home", "goal", "Мякушко Сергій"),
            (43, "away", "substitution", "Мезенцев Владислав"),
            (56, "home", "goal", "Сахненко Олексій"),
            (59, "home", "yellow-card", "Сахненко Олексій"),
            (62, "home", "substitution", "Головатенко Андрій"),
            (63, "home", "yellow-card", "Савчук Олександр"),
            (74, "home", "substitution", "Савчук Олександр"),
            (74, "home", "substitution", "Мякушко Сергій"),
            (77, "away", "substitution", "Коваленко Богдан"),
            (79, "away", "goal", "Караман Ярослав"),
            (85, "away", "substitution", "Грищенко Максим"),
            (86, "home", "substitution", "Ярмак Євгеній"),
            (86, "away", "goal", "Крамар Владислав"),
            (90, "away", "substitution", "Костриця Олександр"),
        ]
        official = []
        for minute, side, kind, name in incidents:
            row = _event(minute, side, kind, name)
            if kind == "goal":
                row["type"] = "Goal"
                row["detail"] = "Penalty" if minute == 56 else "Normal Goal"
            official.append(row)
        return official

    def test_real_16200_partial_api_is_subsequence_of_official(self):
        self.match.home_score = 3
        self.match.away_score = 3
        official = self._real_scored_3_3_timeline()
        # Actual primary display before release: eleven events, missing
        # five official events, sometimes 1 minute early.
        primary = deepcopy([
            official[i] for i in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11)
        ])
        primary[2]["time"]["elapsed"] = 21
        primary[8]["time"]["elapsed"] = 73
        primary[9]["time"]["elapsed"] = 73
        primary[11 - 1]["player"]["name"] = ""
        original = deepcopy(primary)
        selected, source = self.choose(primary, official)
        self.assertEqual(source, "pfl_official")
        self.assertEqual(selected, official)
        self.assertEqual(primary, original)
        render = _build_events(selected, self.match, self.team_ids)
        self.assertEqual(len(render), 16)
        self.assertEqual(sum(e["kind"] == "goal" for e in render), 6)
        self.assertEqual(sum(e["kind"] == "substitution" for e in render), 8)
        self.assertEqual(sum(e["kind"] == "yellow-card" for e in render), 2)
        self.assertEqual(render[-2]["goal_score"], "3:3")

    def test_scored_partial_api_with_gaps_in_chronology(self):
        self.match.home_score = 1
        self.match.away_score = 2
        official = self._real_scored_3_3_timeline()
        # Use only an independently scored official-compatible subset,
        # with gaps anywhere in the chronology.
        primary = deepcopy([official[i] for i in (0, 2, 4, 8, 12)])
        chosen, source = self.choose(primary, official)
        self.assertEqual((chosen, source), (official, "pfl_official"))

    def test_partial_api_event_conflicts_still_fail_closed(self):
        self.match.home_score = 3
        self.match.away_score = 3
        official = self._real_scored_3_3_timeline()
        primary = deepcopy([official[i] for i in (0, 1, 2, 4, 8, 11)])
        for change in ("wrong_team", "unmatched_minute", "new_red",
                       "own_goal", "duplicate_incident", "unknown_event"):
            with self.subTest(change=change):
                altered = deepcopy(primary)
                if change == "wrong_team":
                    altered[0]["team"]["name"] = "HOME"
                elif change == "unmatched_minute":
                    altered[2]["time"]["elapsed"] = 29
                elif change == "new_red":
                    altered[0]["type"] = "Card"
                    altered[0]["detail"] = "Red Card"
                elif change == "own_goal":
                    altered[0]["detail"] = "Own Goal"
                elif change == "duplicate_incident":
                    altered.append(deepcopy(altered[0]))
                else:
                    altered[0]["type"] = "VAR"
                chosen, source = self.choose(altered, official)
                self.assertEqual((chosen, source), (altered, "api_football"))

    def test_v1_zero_zero_incomplete_primary_still_preserves_primary(self):
        primary = deepcopy(self.api[:-1])
        chosen, source = self.choose(primary, self.official)
        self.assertEqual((chosen, source), (primary, "api_football"))

    def test_red_card_source_16196_priority_and_compatibility(self):
        # Real PFL 16196: Victoria - Inhulets 1:0;
        # Komar sent off at 11'. v3 is permitted only with source proof.
        self.match.home_score = 1
        self.match.away_score = 0
        official = [
            _event(11, "away", "yellow-card", "Комар Олександр"),
            _event(60, "home", "goal", "Перший Андрій"),
        ]
        official[0]["detail"] = "Red Card"
        official[1]["type"] = "Goal"
        official[1]["detail"] = "Normal Goal"
        primary = deepcopy(official)
        primary[0]["time"]["elapsed"] = 10
        primary[0]["player"]["name"] = "O. Komar"
        selected, source = self.choose(primary, official)
        self.assertEqual((selected, source), (official, "pfl_official"))
        rendered = _build_events(selected, self.match, self.team_ids)
        self.assertEqual((rendered[0]["kind"], rendered[0]["icon"]),
                         ("red-card", "🟥"))
        self.assertEqual(rendered[1]["goal_score"], "1:0")
        # API events with inconsistent red incident must retain precedence.
        for change in ("unknown_team", "wrong_minute", "unsupported_kind"):
            with self.subTest(change=change):
                conflict = deepcopy(primary)
                if change == "unknown_team":
                    conflict[0]["team"]["name"] = "HOME"
                elif change == "wrong_minute":
                    conflict[0]["time"]["elapsed"] = 25
                else:
                    conflict[0]["type"] = "VAR"
                rows, source = self.choose(conflict, official)
                self.assertEqual((rows, source), (conflict, "api_football"))

    def test_real_16734_own_goal_and_later_equalizer(self):
        # PFL 16734 / canonical 1503987: 1:1, own goal at official
        # minute 69 (API 68) and another goal at minute 79.
        self.match.home_score = 1
        self.match.away_score = 1
        own = _event(69, "home", "goal", "Череватий Гліб")
        own["type"], own["detail"] = "Goal", "Own Goal"
        change = _event(
            69, "home", "substitution",
            "Лященко Олексій", "Барановський Аким",
        )
        equalizer = _event(79, "home", "goal", "Барановський Аким")
        equalizer["type"], equalizer["detail"] = "Goal", "Normal Goal"
        official = [own, change, equalizer]
        api = deepcopy([own, equalizer])
        api[0]["time"]["elapsed"] = 68
        api[0]["team"]["name"] = "AWAY"  # API credits beneficiary
        api[0]["player"]["name"] = "G. Cherevatyi"
        api[1]["time"]["elapsed"] = 77  # API 77', PFL 79', verified 2-min drift
        original = deepcopy(api)
        chosen, source = self.choose(api, official)
        self.assertEqual((chosen, source), (official, "pfl_official"))
        self.assertEqual(api, original)
        displayed = _build_events(chosen, self.match, self.team_ids)
        self.assertEqual(len(displayed), 3)
        self.assertEqual(
            [(e["kind"], e.get("goal_score")) for e in displayed],
            [("goal", "0:1"), ("substitution", None), ("goal", "1:1")],
        )
        self.assertEqual(displayed[0]["side"], "home")
        self.assertEqual(displayed[0]["detail"], "Own Goal")

        # API mark of an ordinary goal instead of own goal must not
        # be silently reconciled.
        mismatch = deepcopy(api)
        mismatch[0]["detail"] = "Normal Goal"
        rows, source = self.choose(mismatch, official)
        self.assertEqual((rows, source), (mismatch, "api_football"))

        # Three-minute goal drift is still conflicting.
        mismatch = deepcopy(api)
        mismatch[1]["time"]["elapsed"] = 76
        rows, source = self.choose(mismatch, official)
        self.assertEqual((rows, source), (mismatch, "api_football"))

        # The unique ±2 exception requires BOTH own-goal observations.
        missing_own_goal = deepcopy(api[1:])
        rows, source = self.choose(missing_own_goal, official)
        self.assertEqual((rows, source), (missing_own_goal, "api_football"))

        # Card or substitution minute differences remain strict ±1.
        api_with_sub = deepcopy(api)
        api_with_sub.append(deepcopy(change))
        api_with_sub[-1]["time"]["elapsed"] = 67
        rows, source = self.choose(api_with_sub, official)
        self.assertEqual((rows, source), (api_with_sub, "api_football"))

    def test_real_16635_own_goal_must_count_for_opponent(self):
        # PFL 16635: 0:1; official own goal 51', API minute 52.
        self.match.home_score = 0
        self.match.away_score = 1
        official = [_event(51, "home", "goal", "Чібуезе Принс Чісом")]
        official[0]["type"] = "Goal"
        official[0]["detail"] = "Own Goal"
        api = deepcopy(official)
        api[0]["time"]["elapsed"] = 52
        api[0]["team"]["name"] = "AWAY"  # API credits beneficiary
        chosen, source = self.choose(api, official)
        self.assertEqual((chosen, source), (official, "pfl_official"))
        displayed = _build_events(chosen, self.match, self.team_ids)
        self.assertEqual(displayed[0]["goal_score"], "0:1")
        self.assertEqual(displayed[0]["side"], "home")

    def test_own_goal_team_or_minutes_conflict_blocks_source_change(self):
        self.match.home_score = 0
        self.match.away_score = 1
        official = [_event(51, "home", "goal", "Чібуезе Принс Чісом")]
        official[0]["type"] = "Goal"
        official[0]["detail"] = "Own Goal"
        for what in ("opposite_team", "wrong_minute", "missed_penalty",
                     "unsupported_event"):
            with self.subTest(what=what):
                primary = deepcopy(official)
                primary[0]["team"]["name"] = "AWAY"
                if what == "opposite_team":
                    primary[0]["team"]["name"] = "HOME"
                elif what == "wrong_minute":
                    primary[0]["time"]["elapsed"] = 55
                elif what == "missed_penalty":
                    primary[0]["detail"] = "Missed Penalty"
                else:
                    primary[0]["type"] = "VAR"
                rows, src = self.choose(primary, official)
                self.assertEqual((rows, src), (primary, "api_football"))

    def test_invalid_primary_minutes_keeps_primary(self):
        conflict = deepcopy(self.api)
        conflict[2]["time"]["elapsed"] = "60"
        rows, source = self.choose(conflict)
        self.assertEqual((rows, source), (conflict, "api_football"))
