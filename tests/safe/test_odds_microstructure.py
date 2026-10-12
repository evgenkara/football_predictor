import hashlib
import json

import pytest

from predictions.services.model_arena.odds_microstructure import (
    append_snapshot, bookmaker_aggregation, connect_store, dedupe_key,
    favorite_flip, hours_to_kickoff, implied_probability, market_overround,
    normalize_capture, price_movement, timeline_report,
    verify_freeze, prospective_capture_eligible, outcome_timeline_features,
)


def sample_snapshot(captured="2026-09-20T12:00:00+00:00", updated="2026-09-20T11:00:00+00:00", odd="2.10", snapshot_id=1):
    books = [{"id": 1, "name": "A", "bets": [
        {"id": 1, "name": "Match Winner", "values": [{"value": "Home", "odd": odd}, {"value": "Draw", "odd": "3.2"}, {"value": "Away", "odd": "3.6"}]},
        {"id": 8, "name": "Both Teams Score", "values": [{"value": "Yes", "odd": "1.8"}, {"value": "No", "odd": "2.0"}]},
    ]}, {"id": 2, "name": "B", "bets": [
        {"id": 1, "name": "Match Winner", "values": [{"value": "Home", "odd": "2.0"}]},
    ]}]
    return {"id": snapshot_id, "match_id": 101, "fixture_id": "202",
            "kickoff": "2026-09-20T18:00:00+00:00", "captured_at": captured,
            "raw_data": {"response": [{"update": updated, "bookmakers": books}]}}


def test_bookmaker_normalization_and_append_only(tmp_path):
    source = sample_snapshot()
    rows, issues = normalize_capture(source)
    assert len(rows) == 6 and issues == {}
    assert len({(r["bookmaker_key"], r["market_family"], r["outcome"]) for r in rows}) == 6
    assert rows == normalize_capture(source)[0]
    assert len({dedupe_key(r) for r in rows}) == 6
    db = connect_store(tmp_path / "quotes.sqlite3")
    assert append_snapshot(db, source)[0] == 6
    assert append_snapshot(db, source)[0] == 0
    changed = sample_snapshot(captured="2026-09-20T13:00:00+00:00", updated="2026-09-20T12:30:00+00:00", odd="2.15", snapshot_id=2)
    assert append_snapshot(db, changed)[0] == 6
    assert timeline_report(db)["1X2"]["matches_ge_2"] == 1
    assert db.execute("SELECT COUNT(*) FROM observations WHERE market_family='1X2' AND outcome='H'").fetchone()[0] == 4
    db.close()


def test_same_price_new_real_provider_update_preserved(tmp_path):
    db = connect_store(tmp_path / "quotes.sqlite3")
    append_snapshot(db, sample_snapshot())
    newer = sample_snapshot(captured="2026-09-20T13:00:00+00:00", updated="2026-09-20T12:45:00+00:00", snapshot_id=2)
    assert append_snapshot(db, newer)[0] == 6
    db.close()


def test_post_kickoff_and_provider_update_excluded():
    assert normalize_capture(sample_snapshot(captured="2026-09-20T18:00:00+00:00"))[1]["excluded_post_kickoff"] == 1
    rows, issues = normalize_capture(sample_snapshot(updated="2026-09-20T19:00:00+00:00"))
    assert not rows and issues["excluded_post_kickoff"] == 1


def test_no_backfill_and_kickoff_boundary():
    source = sample_snapshot()
    assert not prospective_capture_eligible(source, "2026-09-20T12:00:01+00:00")
    assert prospective_capture_eligible(source, "2026-09-20T12:00:00+00:00")
    source["captured_at"] = source["kickoff"]
    assert not prospective_capture_eligible(source, "2026-09-20T12:00:00+00:00")


def test_market_math_and_movement():
    assert hours_to_kickoff("2026-09-20T18:00:00+00:00", "2026-09-20T12:00:00+00:00") == 6
    assert implied_probability(2) == .5
    assert market_overround({"H": 2, "D": 3, "A": 3}, "1X2") == pytest.approx(1/6)
    assert market_overround({"YES": 1.8, "NO": 2}, "BTTS") == pytest.approx(1/1.8 + .5 - 1)
    agg = bookmaker_aggregation([2, 3, 4])
    assert (agg["median"], agg["best"], agg["std"], agg["range"], agg["iqr"]) == pytest.approx((3, 4, (2/3)**.5, 2, 1))
    first = {"odds": 2, "captured_at": "2026-09-20T12:00:00+00:00"}
    last = {"odds": 2.5, "captured_at": "2026-09-20T14:00:00+00:00"}
    movement = price_movement(first, last)
    assert movement["delta_implied_probability"] == pytest.approx(-.1)
    assert movement["movement_per_hour"] == pytest.approx(-.05)
    assert movement["movement_direction"] == "DOWN"
    assert outcome_timeline_features([last, first])["observation_count"] == 2
    assert favorite_flip({"H": .5, "A": .3, "D": .2}, {"H": .3, "A": .5, "D": .2})


def test_invalid_odds_and_duplicate_payload_value():
    source = sample_snapshot()
    values = source["raw_data"]["response"][0]["bookmakers"][0]["bets"][0]["values"]
    values.append(dict(values[0]))
    values.append({"value": "Home", "odd": "1"})
    rows, issues = normalize_capture(source)
    assert len(rows) == 6
    assert issues["duplicate_quote"] == 1
    assert issues["impossible_odds"] == 1


def test_utc_and_local_dst_do_not_change_elapsed_hours():
    assert hours_to_kickoff("2026-10-25T02:30:00+00:00", "2026-10-25T00:30:00+00:00") == 2


def test_freeze_hash_and_schema_guard(tmp_path):
    from predictions.services.model_arena.odds_microstructure import MARKETS
    payload = (json.dumps({"experiment": "odds_microstructure_v1", "schema_version": 1,
                           "markets": MARKETS, "additional_api_requests_per_day": 0}) + "\n").encode()
    (tmp_path / "freeze.json").write_bytes(payload)
    (tmp_path / "freeze.sha256").write_text(hashlib.sha256(payload).hexdigest())
    assert verify_freeze(tmp_path)[1] == hashlib.sha256(payload).hexdigest()
    (tmp_path / "freeze.json").write_bytes(payload + b" ")
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_freeze(tmp_path)
