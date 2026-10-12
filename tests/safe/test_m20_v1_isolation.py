from pathlib import Path


def test_odds_microstructure_v1_archives_legacy_t24_only():
    source = Path(
        "predictions/services/model_arena/"
        "odds_microstructure.py"
    ).read_text()

    start = source.index(
        "def archive_new_snapshots"
    )

    block = source[start:]

    assert 'snapshot_label="T24"' in block

    for label in (
        "M20_T24",
        "M20_T6",
        "M20_T1",
    ):
        assert label not in block


def test_odds_microstructure_v1_report_uses_t24_only():
    source = Path(
        "predictions/management/commands/"
        "report_magicscore_odds_microstructure.py"
    ).read_text()

    assert source.count(
        'snapshot_label="T24"'
    ) >= 3


def test_market_universe_v1_reads_legacy_t24_only():
    source = Path(
        "predictions/management/commands/"
        "audit_magicscore_market_universe.py"
    ).read_text()

    assert 'snapshot_label="T24"' in source

    for label in (
        "M20_T24",
        "M20_T6",
        "M20_T1",
    ):
        assert label not in source
