"""Prospective M12 freeze, chronology, policy and settlement invariants."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from django.core.management.base import CommandError

from predictions.services.model_arena.m12_shadow import (
    CHECKPOINTS, POLICIES, build_day_rows, checkpoint_progress,
    eligible_shadow_rows, join_settlements, live_status, load_freeze,
    policy_picks, policy_summary, ranked_decisions, validate_ledgers,
)


ROOT = Path("artifacts/model_arena/daily_selector_m12_v1")
M10 = Path("artifacts/model_arena/market_residual_m10_v1")
CANDIDATE = Path("artifacts/model_arena/candidate_outcome_v2")
FREEZE, DIGEST = load_freeze(ROOT, M10, CANDIDATE)


def row(match=1, outcome=0, probability=.6, odds=2.0,
        kickoff="2026-09-20T17:00:00+00:00",
        frozen="2026-09-20T13:00:00+00:00"):
    return dict(match_id=match, outcome=outcome, outcome_key="HDA"[outcome],
                kickoff=kickoff, candidate_frozen_at=frozen, odds=odds,
                market_probability=.5, rich_avg_probability=.5,
                m7r_probability=.5, m10r_probability=probability,
                m10r_predicted_ev=probability*odds-1,
                m10_freeze_sha256=FREEZE["m10r_prospective_freeze"]["sha256"],
                candidate_freeze_sha256=FREEZE["candidate_outcome_v2"]["freeze_sha256"])


def test_no_backfill_and_primary_market():
    rows = [row(1, frozen="2026-09-20T12:40:16+00:00"),
            row(2, frozen=FREEZE["frozen_at"]), row(3, odds=2.50)]
    assert [r["match_id"] for r in eligible_shadow_rows(rows, FREEZE, DIGEST)] == [2]


def test_one_match_hda_and_ev_tie_break():
    rows = [row(1, 2), row(1, 1), row(1, 0), row(2)]
    ranked = ranked_decisions(rows)["2026-09-20"]
    assert len(ranked) == 2
    assert ranked[0]["outcome_key"] == "H"
    rows[1]["odds"] = 2.1
    rows[1]["m10r_predicted_ev"] = rows[1]["m10r_probability"]*2.1-1
    assert ranked_decisions(rows)["2026-09-20"][0]["outcome_key"] == "D"


def test_top_k_floor_boundary_and_weakest():
    ranked = ranked_decisions([row(1, probability=.7), row(2, probability=.6),
                               row(3, probability=.55)])["2026-09-20"]
    assert len(policy_picks(ranked, "M12_TOP1")[0]) == 1
    assert len(policy_picks(ranked, "M12_TOP20")[0]) == 3
    assert [r["match_id"] for r in policy_picks(ranked, "M12_P55")[0]] == [1, 2, 3]
    assert [r["match_id"] for r in policy_picks(ranked, "M12_P60")[0]] == [1, 2]
    result = build_day_rows("2026-09-20", ranked, "2026-09-21T00:00:00+00:00", DIGEST)
    top3 = [r for r in result if r["policy"] == "M12_TOP3"]
    assert {r["daily_weakest_selected_probability"] for r in top3} == {.55}
    assert len({(r["policy"], r["local_date"], r["match_id"]) for r in result}) == len(result)


def test_current_day_live_and_dst():
    # Kyiv shifts from UTC+3 to UTC+2 on 2026-10-25.
    rows = [row(1, kickoff="2026-10-24T21:30:00+00:00"),
            row(2, kickoff="2026-10-25T22:30:00+00:00")]
    ranked = ranked_decisions(rows)
    assert sorted(ranked) == ["2026-10-25", "2026-10-26"]
    live = live_status("2026-10-25", ranked, rows, DIGEST)
    assert live["status"] == "LIVE / NOT FINALIZED"
    assert live["rich_primary_matches"] == 1
    assert live["policy_counts"]["M12_TOP20"] == 1


def test_multiple_missed_days_chronological_and_repeated_run(monkeypatch, tmp_path):
    from predictions.services.model_arena import m12_shadow
    rows = [row(1), row(2, kickoff="2026-09-22T17:00:00+00:00")]
    original_read = m12_shadow.read_jsonl
    monkeypatch.setattr(m12_shadow, "load_freeze", lambda *_: (FREEZE, DIGEST))
    monkeypatch.setattr(m12_shadow, "read_jsonl", lambda path: rows if Path(path).name ==
                        "prospective_shadow.jsonl" else original_read(path))
    now = datetime(2026, 9, 24, 1, 0, tzinfo=timezone.utc)
    _, new_days, days, selections = m12_shadow.collect(tmp_path, tmp_path, tmp_path, now)
    assert new_days == ["2026-09-20", "2026-09-21", "2026-09-22", "2026-09-23"]
    assert days[1]["available_match_decisions"] == 0
    assert days[-1]["available_match_decisions"] == 0
    assert len(selections) == 16
    before = (tmp_path / m12_shadow.SELECTIONS).read_bytes()
    _, repeated, _, _ = m12_shadow.collect(tmp_path, tmp_path, tmp_path, now)
    assert repeated == []
    assert (tmp_path / m12_shadow.SELECTIONS).read_bytes() == before
    with pytest.raises(CommandError, match="Current/future"):
        validate_ledgers(days, selections, DIGEST, "2026-09-23")


def test_finalized_ledger_immutable_while_live_changes(monkeypatch, tmp_path):
    from predictions.services.model_arena import m12_shadow
    inputs = [row(1)]
    original_read = m12_shadow.read_jsonl
    monkeypatch.setattr(m12_shadow, "load_freeze", lambda *_: (FREEZE, DIGEST))
    monkeypatch.setattr(m12_shadow, "read_jsonl", lambda path: inputs if Path(path).name ==
                        "prospective_shadow.jsonl" else original_read(path))
    now = datetime(2026, 9, 21, 1, 0, tzinfo=timezone.utc)
    m12_shadow.collect(tmp_path, tmp_path, tmp_path, now)
    final_before = (tmp_path / m12_shadow.SELECTIONS).read_bytes()
    inputs.append(row(2, kickoff="2026-09-21T17:00:00+00:00"))
    live, new_days, _, _ = m12_shadow.collect(tmp_path, tmp_path, tmp_path, now)
    assert new_days == []
    assert live["rich_primary_matches"] == 1
    assert (tmp_path / m12_shadow.SELECTIONS).read_bytes() == final_before
    inputs.append(row(3, kickoff="2026-09-20T17:30:00+00:00"))
    m12_shadow.collect(tmp_path, tmp_path, tmp_path, now)
    assert (tmp_path / m12_shadow.SELECTIONS).read_bytes() == final_before


def test_incomplete_today_never_finalized(monkeypatch, tmp_path):
    from predictions.services.model_arena import m12_shadow
    original_read = m12_shadow.read_jsonl
    monkeypatch.setattr(m12_shadow, "load_freeze", lambda *_: (FREEZE, DIGEST))
    monkeypatch.setattr(m12_shadow, "read_jsonl", lambda path: [row()] if Path(path).name ==
                        "prospective_shadow.jsonl" else original_read(path))
    now = datetime(2026, 9, 20, 17, 0, tzinfo=timezone.utc)
    live, new_days, days, selections = m12_shadow.collect(tmp_path, tmp_path, tmp_path, now)
    assert live["local_date"] == "2026-09-20"
    assert live["rich_primary_matches"] == 1
    assert new_days == days == selections == []
    assert (tmp_path / m12_shadow.DAYS).read_text() == ""
    assert (tmp_path / m12_shadow.SELECTIONS).read_text() == ""


def test_late_settlement_pending_then_settled():
    ranked = ranked_decisions([row(1)])["2026-09-20"]
    selections = build_day_rows("2026-09-20", ranked, "2026-09-21T00:00:00+00:00", DIGEST)
    marker = {"local_date": "2026-09-20"}
    pending = policy_summary("M12_TOP1", [marker], join_settlements(selections, [],
        FREEZE["candidate_outcome_v2"]["freeze_sha256"]))
    assert (pending["picks"], pending["settled"], pending["pending"]) == (1, 0, 1)
    settlement = dict(match_id=1, outcome=0, hit=True,
                      freeze_sha256=FREEZE["candidate_outcome_v2"]["freeze_sha256"])
    complete = policy_summary("M12_TOP1", [marker], join_settlements(selections, [settlement],
        FREEZE["candidate_outcome_v2"]["freeze_sha256"]))
    assert (complete["settled"], complete["accuracy"], complete["profit_units"]) == (1, 1, 1.0)
    with pytest.raises(CommandError, match="settlement freeze"):
        join_settlements(selections, [{**settlement, "freeze_sha256": "bad"}],
                         FREEZE["candidate_outcome_v2"]["freeze_sha256"])


def test_checkpoint_and_hash_guards(tmp_path):
    assert checkpoint_progress(49)["status"] == "INSUFFICIENT PROSPECTIVE SAMPLE"
    assert checkpoint_progress(50)["next"] == 100
    assert checkpoint_progress(1000)["next"] is None
    with pytest.raises(CommandError, match="freeze hash"):
        (tmp_path / "prospective_policy_freeze.json").write_text(json.dumps(FREEZE))
        (tmp_path / "prospective_policy_freeze.sha256").write_text("bad")
        load_freeze(tmp_path, M10, CANDIDATE)
    bad = row()
    bad["m10_freeze_sha256"] = "bad"
    with pytest.raises(CommandError, match="M10R shadow freeze"):
        eligible_shadow_rows([bad], FREEZE, DIGEST)


def test_duplicate_shadow_rows_rejected():
    with pytest.raises(CommandError, match="Duplicate M10R"):
        eligible_shadow_rows([row(), row()], FREEZE, DIGEST)
