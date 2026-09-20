"""Fixed M12 reliability policies, chronology and frozen source guards."""

import gzip
import hashlib
import json
import shutil
from pathlib import Path

import pytest
from django.core.management.base import CommandError

from predictions.management.commands.run_magicscore_daily_selector_m12 import (
    load_verified_experts, render, validation_rich_rows,
)
from predictions.services.model_arena.daily_selector_m12 import (
    choose_decisions, in_universe, local_date, rank_by_day, select_policy,
    summarize_policy,
)


SOURCE = Path("artifacts/model_arena/candidate_outcome_v2_backtest/candidate_outcome_v2_backtest.jsonl.gz")
M7_ROOT = Path("artifacts/model_arena/candidate_scorer_m7_v1")
M10_ROOT = Path("artifacts/model_arena/market_residual_m10_v1")
M12_ROOT = Path("artifacts/model_arena/daily_selector_m12_v1")


def candidate(match_id, outcome=0, odds=2.0, market=.5, m7=.5, m10=.5,
              kickoff="2026-09-15T12:00:00+00:00"):
    return dict(match_id=match_id, outcome=outcome, outcome_key="HDA"[outcome],
                odds=odds, market_probability=market, m7r_probability=m7,
                m10r_probability=m10, hit=outcome == 0, kickoff=kickoff,
                rich_available=True)


def test_one_outcome_max_and_hda_tie_break():
    rows = [candidate(1, 2), candidate(1, 1), candidate(1, 0), candidate(2)]
    chosen = choose_decisions(rows, "PRIMARY", "M10R")
    assert len(chosen) == len({row["match_id"] for row in chosen}) == 2
    assert chosen[0]["outcome_key"] == "H"


def test_probability_first_then_ev_or_market_lower_odds():
    rows = [candidate(1, 0, odds=2.0), candidate(1, 1, odds=2.2)]
    assert choose_decisions(rows, "PRIMARY", "M10R")[0]["outcome_key"] == "D"
    assert choose_decisions(rows, "PRIMARY", "M7R")[0]["outcome_key"] == "D"
    assert choose_decisions(rows, "PRIMARY", "MARKET")[0]["outcome_key"] == "H"
    rows[0]["m10r_probability"] = .51
    assert choose_decisions(rows, "PRIMARY", "M10R")[0]["outcome_key"] == "H"


def test_kyiv_local_date_conversion():
    assert local_date("2026-09-15T22:30:00+00:00").isoformat() == "2026-09-16"
    assert local_date("2026-09-15T20:30:00+00:00").isoformat() == "2026-09-15"


def test_top_k_deterministic_cap_and_short_day():
    rows = [candidate(2, m10=.6), candidate(1, m10=.6), candidate(3, m10=.5)]
    ranked = rank_by_day(choose_decisions(rows, "PRIMARY", "M10R"))
    day = "2026-09-15"
    assert [row["match_id"] for row in ranked[day]] == [1, 2, 3]
    assert len(select_policy(ranked, k=1)[day]) == 1
    assert len(select_policy(ranked, k=3)[day]) == 3
    assert len(select_policy(ranked, k=10)[day]) == 3
    assert [row["match_id"] for row in rank_by_day(choose_decisions(rows, "PRIMARY", "M10R"))[day]] == [1, 2, 3]


def test_probability_floor_inclusive_boundary():
    rows = [candidate(1, m10=.55), candidate(2, m10=.549999), candidate(3, m10=.60)]
    ranked = rank_by_day(choose_decisions(rows, "PRIMARY", "M10R"))
    selected = select_policy(ranked, floor=.55)["2026-09-15"]
    assert {row["match_id"] for row in selected} == {1, 3}


def test_primary_excludes_250_shadow_includes_300():
    assert not in_universe(candidate(1, odds=2.50), "PRIMARY")
    assert in_universe(candidate(1, odds=2.50), "SHADOW")
    assert in_universe(candidate(1, odds=3.00), "SHADOW")
    assert not in_universe(candidate(1, odds=3.01), "SHADOW")


def test_daily_weakest_pick_probability():
    rows = [candidate(1, m10=.70), candidate(2, m10=.60), candidate(3, m10=.55)]
    ranked = rank_by_day(choose_decisions(rows, "PRIMARY", "M10R"))
    summary = summarize_policy(ranked, select_policy(ranked, k=2), k=2)
    assert summary["median_daily_floor_probability"] == .60
    assert summary["days_reaching_full_k"] == 1


def test_validation_cutoff_and_match_overlap():
    rows = [candidate(1, kickoff="2026-09-14T23:59:59+00:00"),
            candidate(2, kickoff="2026-09-15T00:00:00+00:00")]
    assert [row["match_id"] for row in validation_rich_rows(rows)] == [2]
    with pytest.raises(CommandError, match="also appears"):
        validation_rich_rows([rows[0], {**rows[1], "match_id": 1}])


def test_source_and_model_hash_guards(tmp_path):
    load_verified_experts(SOURCE, M7_ROOT, M10_ROOT)
    bad_source = tmp_path / "bad.gz"
    bad_source.write_bytes(b"changed")
    with pytest.raises(CommandError, match="source hash"):
        load_verified_experts(bad_source, M7_ROOT, M10_ROOT)
    bad_model = tmp_path / "m10"
    bad_model.mkdir()
    shutil.copy(M10_ROOT / "manifest.json", bad_model)
    shutil.copy(M10_ROOT / "m10r_model.joblib", bad_model)
    with (bad_model / "m10r_model.joblib").open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(CommandError, match="model hash"):
        load_verified_experts(SOURCE, M7_ROOT, bad_model)


def test_report_and_ledgers_reproduce_saved_values():
    report = json.loads((M12_ROOT / "m12_daily_reliability.json").read_text())
    assert render(report) == (M12_ROOT / "m12_daily_reliability.txt").read_text()
    with gzip.open(M12_ROOT / "m12_validation_selections.jsonl.gz", "rt") as stream:
        selections = [json.loads(line) for line in stream]
    with gzip.open(M12_ROOT / "m12_daily_summary.jsonl.gz", "rt") as stream:
        daily = [json.loads(line) for line in stream]
    for universe in ("PRIMARY", "SHADOW"):
        for selector in ("MARKET", "M7R", "M10R"):
            for k in (1, 3, 5, 10, 20):
                policy = f"TOP{k}"
                rows = [row for row in selections if row["universe"] == universe
                        and row["selector"] == selector and row["policy"] == policy]
                expected = report["top_k"][universe][selector][policy]["selections_n"]
                assert len(rows) == expected
                assert len({(row["local_date"], row["match_id"]) for row in rows}) == len(rows)
                assert all(sum(r["local_date"] == day for r in rows) <= k
                           for day in {r["local_date"] for r in rows})
    assert daily
    assert hashlib.sha256(SOURCE.read_bytes()).hexdigest() == json.loads(
        (M12_ROOT / "manifest.json").read_text())["source_sha256"]


def test_prospective_policy_freeze_is_hashed_and_parallel():
    path = M12_ROOT / "prospective_policy_freeze.json"
    expected = (M12_ROOT / "prospective_policy_freeze.sha256").read_text().split()[0]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
    freeze = json.loads(path.read_text())
    assert freeze["no_backfill"] is True
    assert freeze["all_policies_parallel"] is True
    assert freeze["not_connected_to_prospective_cycle"] is True
    assert set(freeze["policies"]) == {
        "M12_TOP1", "M12_TOP3", "M12_TOP5", "M12_TOP10", "M12_TOP20",
        "M12_P50", "M12_P55", "M12_P60", "M12_P65", "M12_P70",
    }
    assert all(policy["checkpoints"] == [50, 100, 250, 500, 1000]
               for policy in freeze["policies"].values())
