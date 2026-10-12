"""Frozen M10R prospective safety and selection invariants."""

import gzip
import hashlib
import io
import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path

import joblib
import numpy as np
import pytest
from django.core.management.base import CommandError
from django.core.management import call_command

from predictions.management.commands.collect_magicscore_m10r_shadow import Command as CollectCommand
from predictions.management.commands.report_magicscore_m10r_shadow import Command as ReportCommand
from predictions.management.commands.run_magicscore_candidate_scorer_m7 import load_close_rows
from predictions.services.model_arena.m10r_shadow import (
    daily_availability, load_frozen_m10r, load_prospective_freeze,
    new_rich_candidates, predict_m10r, select_top_one,
)


ROOT = Path("artifacts/model_arena/market_residual_m10_v1")
CANDIDATE_ROOT = Path("artifacts/model_arena/candidate_outcome_v2")


def synthetic(match_id, outcome, probability=.5, odds=2.0, day="2026-09-21"):
    return dict(match_id=match_id, outcome=outcome, outcome_key="HDA"[outcome],
                kickoff=f"{day}T12:00:00+00:00", frozen_at="2026-09-20T12:30:00+00:00",
                rich_avg_probability=.4, odds=odds, m10r_probability=probability)


def test_freeze_hash_and_policy(tmp_path):
    freeze, freeze_hash = load_prospective_freeze(ROOT, CANDIDATE_ROOT)
    assert freeze["no_backfill"] is True
    assert len(freeze_hash) == 64
    shutil.copy(ROOT / "prospective_freeze.json", tmp_path)
    (tmp_path / "prospective_freeze.sha256").write_text("0" * 64 + "  prospective_freeze.json\n")
    with pytest.raises(CommandError, match="freeze hash mismatch"):
        load_prospective_freeze(tmp_path, CANDIDATE_ROOT)


def test_no_backfill_and_duplicate_prevention():
    freeze, _ = load_prospective_freeze(ROOT, CANDIDATE_ROOT)
    start = datetime.fromisoformat(freeze["frozen_at"])
    candidate_hash = freeze["candidate_outcome_v2"]["freeze_sha256"]
    old = synthetic(1, 0)
    old["frozen_at"] = "2026-09-20T11:44:02+00:00"
    new = synthetic(2, 0)
    duplicate = dict(new)
    for row in (old, new, duplicate):
        row["freeze_sha256"] = candidate_hash
    selected = new_rich_candidates([old, new, duplicate], set(), start, candidate_hash)
    assert [(row["match_id"], row["outcome"]) for row in selected] == [(2, 0)]
    assert new_rich_candidates([new], {(2, 0)}, start, candidate_hash) == []


def test_scorer_reproduces_research_ledger_and_deterministic():
    model, _ = load_frozen_m10r(ROOT)
    rows = [row for row in load_close_rows(
        "artifacts/model_arena/candidate_outcome_v2_backtest/candidate_outcome_v2_backtest.jsonl.gz")
        if row["rich_available"] is True and row["kickoff"] >= "2026-09-15T00:00:00+00:00"]
    with gzip.open(ROOT / "m10_time_validation_predictions.jsonl.gz", "rt") as stream:
        ledger = [json.loads(line) for line in stream]
    probabilities = predict_m10r(model, rows)
    assert [(row["match_id"], row["outcome"]) for row in rows] == [
        (row["match_id"], row["outcome"]) for row in ledger]
    np.testing.assert_array_equal(probabilities, [row["m10r_probability"] for row in ledger])
    assert predict_m10r(model, [rows[0]])[0] == predict_m10r(model, [rows[0]])[0]


def test_serialization_and_model_hash_guard(tmp_path):
    model, _ = load_frozen_m10r(ROOT)
    path = tmp_path / "copy.joblib"
    joblib.dump(model, path)
    copy = joblib.load(path)
    row = next(row for row in load_close_rows(
        "artifacts/model_arena/candidate_outcome_v2_backtest/candidate_outcome_v2_backtest.jsonl.gz")
        if row["rich_available"] is True)
    assert predict_m10r(copy, [row])[0] == predict_m10r(model, [row])[0]
    shutil.copy(ROOT / "manifest.json", tmp_path)
    shutil.copy(ROOT / "m10r_model.joblib", tmp_path)
    with (tmp_path / "m10r_model.joblib").open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(CommandError, match="model hash mismatch"):
        load_frozen_m10r(tmp_path)
    with pytest.raises(CommandError, match="manifest hash mismatch"):
        load_frozen_m10r(ROOT, "0" * 64)


def test_top_one_tie_break_and_one_per_match():
    rows = [synthetic(1, 2), synthetic(1, 1), synthetic(1, 0), synthetic(2, 2)]
    selected = select_top_one(rows, "m10r_probability", 0.0)
    assert len(selected) == len({row["match_id"] for row in selected}) == 2
    assert selected[0]["outcome_key"] == "H"
    rows[1]["m10r_probability"] = .6
    rows[1]["odds"] = 5 / 3
    assert select_top_one(rows, "m10r_probability", 0.0)[0]["outcome_key"] == "D"


def test_daily_availability_includes_zero_pick_day():
    all_rows = [synthetic(1, 0), synthetic(2, 0), synthetic(3, 0, day="2026-09-22")]
    result = daily_availability(all_rows, all_rows[:2])
    assert result["calendar_days_represented"] == 2
    assert result["days_with_at_least_1_pick"] == 1
    assert result["median_picks_per_day"] == 1.0
    assert result["min_picks_per_day"] == 0
    assert result["max_picks_per_day"] == 2


def test_collector_appends_only_post_freeze_rich_row_once(tmp_path):
    model_root, candidate_root = tmp_path / "m10", tmp_path / "candidate"
    model_root.mkdir()
    candidate_root.mkdir()
    for name in ("manifest.json", "m10r_model.joblib"):
        shutil.copy(ROOT / name, model_root)
    for name in ("freeze.json", "freeze.sha256"):
        shutil.copy(CANDIDATE_ROOT / name, candidate_root)
    freeze = json.loads((ROOT / "prospective_freeze.json").read_text())
    freeze["m10r_model"]["path"] = str(model_root / "m10r_model.joblib")
    freeze["manifest"]["path"] = str(model_root / "manifest.json")
    freeze["candidate_outcome_v2"]["freeze_path"] = str(candidate_root / "freeze.json")
    freeze_path = model_root / "prospective_freeze.json"
    freeze_path.write_text(json.dumps(freeze, sort_keys=True) + "\n")
    freeze_hash = hashlib.sha256(freeze_path.read_bytes()).hexdigest()
    (model_root / "prospective_freeze.sha256").write_text(freeze_hash + "  prospective_freeze.json\n")
    source_rows = [json.loads(line) for line in
                   (CANDIDATE_ROOT / "candidates.jsonl").read_text().splitlines()
                   if line and json.loads(line)["rich_avg_probability"] is not None]
    old, new = dict(source_rows[0]), dict(source_rows[1])
    start = datetime.fromisoformat(freeze["frozen_at"])
    old["frozen_at"] = (start - timedelta(seconds=1)).isoformat()
    new["frozen_at"] = (start + timedelta(seconds=1)).isoformat()
    (candidate_root / "candidates.jsonl").write_text(
        json.dumps(old) + "\n" + json.dumps(new) + "\n")
    kwargs = dict(m10_root=str(model_root), candidate_root=str(candidate_root),
                  m7_root="artifacts/model_arena/candidate_scorer_m7_v1")
    call_command(CollectCommand(), **kwargs)
    call_command(CollectCommand(), **kwargs)
    lines = (model_root / "prospective_shadow.jsonl").read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["match_id"] == new["match_id"]
    settlement = dict(match_id=new["match_id"], outcome=new["outcome"], hit=True,
                      profit_units=float(new["odds"]) - 1,
                      freeze_sha256=freeze["candidate_outcome_v2"]["freeze_sha256"])
    (candidate_root / "settlements.jsonl").write_text(json.dumps(settlement) + "\n")
    output = io.StringIO()
    call_command(ReportCommand(), m10_root=str(model_root),
                 candidate_root=str(candidate_root), stdout=output)
    assert "settled: 1" in output.getvalue()
    assert "M10R" in output.getvalue()
