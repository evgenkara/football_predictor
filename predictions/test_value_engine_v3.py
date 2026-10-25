"""Engine v3: exactly shaped Matrix v2 fixtures, pure offline tests."""
import unittest
from datetime import datetime, timedelta, timezone

from predictions.services.model_arena import value_engine_v3 as eng

BASE = datetime(2026, 8, 1, 12, tzinfo=timezone.utc)


def feature(mid=1, *, day=0, p=.78, books=3, provider="api_football",
            market="OU25", age_minutes=5, result_leak=False):
    kickoff = BASE+timedelta(days=day, hours=2, minutes=mid % 5)
    decision = kickoff-timedelta(hours=1)
    model = {"probability": {"OVER": p, "UNDER": 1-p},
             "joint_probability": {"OVER": p-.02, "UNDER": 1-p+.02},
             "state_asof": (decision-timedelta(minutes=10)).isoformat()}
    price = {"OVER": 1.90, "UNDER": 1.90}
    r = {"match_id": mid, "kickoff": kickoff.isoformat(),
         "decision_asof": decision.isoformat(), "quality": {"temporal_valid": True},
         "models": {market: model},
         "markets": {market: {"available": True,
                             "providers": {provider: {
                                 "available": True, "fresh": True, "bookmaker_count": books,
                                 "captured_at": (decision-timedelta(minutes=age_minutes)).isoformat(),
                                 "median_odds": price}}}}}
    if result_leak:
        r["actual_ou25"] = "OVER"
    return r


def target(raw, actual="OVER"):
    return {"match_id": raw["match_id"], "actual_1x2": "H",
            "actual_ou25": actual, "actual_btts": "YES"}


def history(rows_per_day=10, days=36):
    f, t = [], []
    for day in range(days):
        for i in range(rows_per_day):
            mid = day*100+i+1
            raw = feature(mid, day=day)
            f.append(raw)
            t.append(target(raw, "OVER" if i % 10 < 8 else "UNDER"))
    return f, t


def known(rows):
    return [(eng.extract(row), {"OU25": ("OVER" if i % 10 < 8 else "UNDER")})
            for i, row in enumerate(rows)]


class ValueEngineTests(unittest.TestCase):
    def test_matrix_v2_market_contract(self):
        state = eng.extract(feature())
        self.assertIn("OU25", state["markets"])
        self.assertAlmostEqual(state["markets"]["OU25"]["fair"]["OVER"], .5)
        self.assertEqual(state["markets"]["OU25"]["odds"]["OVER"], 1.9)
        self.assertAlmostEqual(state["markets"]["OU25"]["aux"]["OVER"], .76)

    def test_1x2_legacy_odds_side_names_are_mapped_exactly(self):
        row = feature()
        model = {"probability": {"H": .50, "D": .28, "A": .22},
                 "state_asof": row["models"]["OU25"]["state_asof"]}
        row["models"] = {"1X2": model}
        row["markets"] = {"1X2": {"available": True, "providers": {
            "api_football": {"available": True, "fresh": True,
                             "bookmaker_count": 4,
                             "captured_at": row["decision_asof"],
                             "median_odds": {
                                 "HOME": 1.90, "DRAW": 3.50, "AWAY": 4.20}}}}}
        market = eng.extract(row)["markets"]["1X2"]
        self.assertEqual(market["odds"], {"H": 1.9, "D": 3.5, "A": 4.2})
        self.assertAlmostEqual(sum(market["fair"].values()), 1.0)
        self.assertGreater(market["fair"]["H"], market["fair"]["D"])
        self.assertGreater(market["fair"]["D"], market["fair"]["A"])
        # Mixed aliases must fail closed, not scramble sides.
        row["markets"]["1X2"]["providers"]["api_football"]["median_odds"] = {
            "H": 1.9, "DRAW": 3.5, "AWAY": 4.2}
        self.assertEqual(eng.extract(row)["markets"], {})

    def test_future_quote_rejected_and_noncausal_model(self):
        x = feature(age_minutes=-1)
        self.assertEqual(eng.extract(x)["markets"], {})
        x = feature()
        x["models"]["OU25"]["state_asof"] = (
            BASE+timedelta(hours=3)).isoformat()
        self.assertEqual(eng.extract(x)["markets"], {})

    def test_target_fields_forbidden_even_nested(self):
        with self.assertRaisesRegex(ValueError, "target fields"):
            eng.extract(feature(result_leak=True))
        x = feature()
        x["models"]["OU25"]["home_goals"] = 4
        with self.assertRaisesRegex(ValueError, "target fields"):
            eng.extract(x)

    def test_retired_source_and_bad_bookmaker_count_excluded(self):
        self.assertEqual(eng.extract(feature(provider="oddspapi"))["markets"], {})
        self.assertEqual(eng.extract(feature(books=1))["markets"], {})

    def test_small_history_always_abstains(self):
        state = eng.extract(feature())
        self.assertEqual(eng.choose(state, {})["status"], "NO_PICK")
        self.assertIsNone(eng.fit_evidence(known([feature(mid=i+1) for i in range(10)]), "OU25"))

    def test_positive_causal_skill_can_find_value(self):
        rows, _ = history()
        extracted = [eng.extract(x) for x in rows]
        labels = [(row, {"OU25": ("OVER" if i % 10 < 8 else "UNDER")})
                  for i, row in enumerate(extracted)]
        learned = eng.fit_evidence(labels, "OU25")
        self.assertIsNotNone(learned)
        self.assertGreater(learned["weight"], 0)
        decision = eng.choose(eng.extract(feature(99999, day=40)),
                              {"OU25": learned})
        self.assertEqual(decision["status"], "SINGLE")
        self.assertEqual(decision["market"], "OU25")
        self.assertEqual(decision["side"], "OVER")
        self.assertGreater(decision["edge_lcb"], 0.035)

    def test_correlated_auxiliary_is_not_an_independent_veto(self):
        rows, _ = history()
        extracted = [eng.extract(x) for x in rows]
        evidence = eng.fit_evidence([
            (x, {"OU25": ("OVER" if i % 10 < 8 else "UNDER")})
            for i, x in enumerate(extracted)], "OU25")
        self.assertIsNotNone(evidence)
        state = eng.extract(feature(mid=30000, day=40))
        state["markets"]["OU25"]["aux"] = {"OVER": .45, "UNDER": .55}
        state["markets"]["OU25"]["variants"]["M16D_JOINT"] = {"OVER": .45, "UNDER": .55}
        decision = eng.choose(state, {"OU25": evidence})
        self.assertEqual(decision["status"], "SINGLE")
        self.assertEqual(decision["model_id"], evidence["variant"])

    def test_auxiliary_challenger_can_win_on_prior_dates_only(self):
        rows, _ = history()
        for row in rows:
            row["models"]["OU25"]["probability"] = {"OVER": .52, "UNDER": .48}
            row["models"]["OU25"]["joint_probability"] = {"OVER": .80, "UNDER": .20}
        extracted = [eng.extract(x) for x in rows]
        evidence = eng.fit_evidence([
            (x, {"OU25": ("OVER" if i % 10 < 8 else "UNDER")})
            for i, x in enumerate(extracted)], "OU25")
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence["variant"], "M16D_JOINT")
        new = feature(mid=30000, day=40)
        new["models"]["OU25"]["probability"] = {"OVER": .52, "UNDER": .48}
        new["models"]["OU25"]["joint_probability"] = {"OVER": .80, "UNDER": .20}
        decision = eng.choose(eng.extract(new), {"OU25": evidence})
        self.assertEqual(decision["status"], "SINGLE")
        self.assertEqual(decision["model_id"], "M16D_JOINT")

    def test_m2b_btts_challenger_must_be_validated_before_selection(self):
        rows = []
        for day in range(36):
            for i in range(10):
                raw = feature(day*100+i+1, day=day)
                raw["models"] = {"BTTS": {
                    "state_asof": raw["models"]["OU25"]["state_asof"],
                    "probability": {"YES": .52, "NO": .48},
                    "m2b_probability": {"YES": .80, "NO": .20}}}
                raw["markets"] = {"BTTS": raw["markets"]["OU25"]}
                raw["markets"]["BTTS"]["providers"]["api_football"]["median_odds"] = {
                    "YES": 1.90, "NO": 1.90}
                rows.append(raw)
        observations = [
            (eng.extract(row), {"BTTS": ("YES" if i % 10 < 8 else "NO")})
            for i, row in enumerate(rows)]
        fitted = eng.fit_evidence(observations, "BTTS")
        self.assertIsNotNone(fitted)
        self.assertEqual(fitted["variant"], "M2B_BTTS")
        self.assertGreater(fitted["improvement_lcb"], 0)

    def test_validation_targets_cannot_change_dev_winner(self):
        rows, _ = history()
        extracted = [eng.extract(x) for x in rows]
        original = [(r, {"OU25": ("OVER" if i % 10 < 8 else "UNDER")})
                    for i, r in enumerate(extracted)]
        first = eng.fit_evidence(original, "OU25")
        self.assertIsNotNone(first)
        # Reversing only the last six validation days can veto evidence
        # but cannot make another model/weight win from that late period.
        altered = [(r, dict(label)) for r, label in original]
        for r, label in altered:
            if r["day"] >= extracted[-60]["day"]:
                label["OU25"] = "UNDER"
        later = eng.fit_evidence(altered, "OU25")
        self.assertTrue(later is None or (
            later["variant"], later["weight"]) ==
            (first["variant"], first["weight"]))

    def test_two_leg_pair_requires_same_provider_fresh_prices(self):
        base = BASE+timedelta(days=40)
        p1 = {"match_id": 11, "status": "SINGLE", "day": "2026-09-10",
              "market": "OU25", "side": "OVER", "odds": 1.9, "p_lower": .78,
              "decision": base, "kickoff": base+timedelta(hours=1),
              "quotes": {"api_football": {"captured": base, "odds": {"OVER": 1.9}}}}
        p2 = {**p1, "match_id": 12, "decision": base+timedelta(minutes=2)}
        p2["quotes"] = {"api_football": {"captured": base, "odds": {"OVER": 1.9}}}
        pairs = eng.build_pairs([p1, p2], built_at=base+timedelta(minutes=3))
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["match_ids"], (11, 12))
        p2["quotes"] = {"beton_altenar": {"captured": base, "odds": {"OVER": 1.9}}}
        self.assertEqual(eng.build_pairs([p1, p2]), [])
        p2["quotes"] = {"api_football": {"captured": base, "odds": {"OVER": 1.9}}}
        self.assertEqual(eng.build_pairs([p1, p2], built_at=base+timedelta(hours=2)), [])

    def test_chronological_and_result_independence(self):
        fs, ts = history()
        first, label = eng.chronological(fs, ts)
        self.assertEqual(len(first), len(fs))
        self.assertTrue(any(v["status"] == "SINGLE" for v in first))
        self.assertTrue(any(v["status"] == "NO_PICK" for v in first))
        # Changing the outcome of the most recent match cannot change a prior pick.
        ts[-1]["actual_ou25"] = "UNDER"
        second, _ = eng.chronological(fs, ts)
        self.assertEqual([(v["status"], v.get("market"), v.get("side")) for v in first],
                         [(v["status"], v.get("market"), v.get("side")) for v in second])

    def test_duplicate_feature_or_target_fails_closed(self):
        rows = [feature(1)]
        with self.assertRaisesRegex(ValueError, "duplicate feature"):
            eng.chronological(rows*2, [])
        with self.assertRaisesRegex(ValueError, "duplicate target"):
            eng.chronological(rows, [target(rows[0])]*2)


if __name__ == "__main__":
    unittest.main()
