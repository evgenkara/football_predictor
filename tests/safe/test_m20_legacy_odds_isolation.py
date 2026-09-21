from pathlib import Path


LEGACY_FILES = (
    "predictions/services/model_arena/m14_25_shadow.py",
    "predictions/services/model_arena/m15_double_chance_shadow.py",

    "predictions/management/commands/report_magicscore_v091.py",
    "predictions/management/commands/audit_magicscore_arena_holdout_odds.py",
    "predictions/management/commands/backtest_magicscore_candidate_outcomes_v2.py",
    "predictions/management/commands/report_magicscore_parlay_backtest.py",
    "predictions/management/commands/report_magicscore_single_value_map.py",

    "predictions/management/commands/collect_magicscore_btts_m13_shadow.py",
    "predictions/management/commands/collect_magicscore_selection_v2_shadow.py",
    "predictions/management/commands/report_magicscore_goal_market_v1.py",
    "predictions/management/commands/run_magicscore_totals_m14.py",
    "predictions/management/commands/collect_magicscore_candidate_outcomes.py",
    "predictions/management/commands/run_magicscore_btts_m13.py",
    "predictions/management/commands/validate_magicscore_arena_post_holdout.py",
    "predictions/management/commands/run_magicscore_double_chance_m15.py",
    "predictions/management/commands/collect_magicscore_candidate_outcomes_v2.py",

    "predictions/management/commands/report_magicscore_same_day_parlay_random.py",
    "predictions/management/commands/report_magicscore_telegram_parlay_backtest.py",

    "predictions/services/official_picks.py",
    "predictions/services/official_picks_v2.py",
    "predictions/services/express_shadow.py",
)


def query_blocks(source):
    needle = "ApiFootballOddsSnapshot.objects"
    cursor = 0

    while True:
        pos = source.find(
            needle,
            cursor,
        )

        if pos < 0:
            return

        next_pos = source.find(
            needle,
            pos + len(needle),
        )

        end = (
            next_pos
            if next_pos >= 0
            else min(
                len(source),
                pos + 2200,
            )
        )

        yield source[pos:end]

        cursor = end


def test_all_legacy_snapshot_queries_are_t24_only():
    seen = 0

    for filename in LEGACY_FILES:
        source = Path(
            filename
        ).read_text()

        blocks = list(
            query_blocks(source)
        )

        assert blocks, filename

        for block in blocks:
            seen += 1

            assert (
                'snapshot_label="T24"'
                in block
            ), filename

            assert "M20_T1" not in block
            assert "M20_T6" not in block
            assert "M20_T24" not in block

    assert seen >= len(
        LEGACY_FILES
    )


def test_market_universe_v1_is_t24_only():
    source = Path(
        "predictions/management/commands/"
        "audit_magicscore_market_universe.py"
    ).read_text()

    assert (
        'snapshot_label="T24"'
        in source
    )


def test_microstructure_v1_is_t24_only():
    source = Path(
        "predictions/services/model_arena/"
        "odds_microstructure.py"
    ).read_text()

    start = source.index(
        "def archive_new_snapshots"
    )

    block = source[start:]

    assert (
        'snapshot_label="T24"'
        in block
    )
