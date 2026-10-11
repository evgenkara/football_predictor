#!/usr/bin/env python3
"""LFA P29: strict read-only verification of 20 P27->P28B imported RAWs.

Run from /data/projects/football_predictor with isolated research DB environment:
    python -B scripts/provider_audits/lfa_p29_orm_shadow_audit.py

No flags to write, no HTTP, no migrations, no match-link/replay/materialization.
The actual Django PostgreSQL transaction is declared READ ONLY.
"""
from __future__ import annotations

import os
import sys
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import lfa_p28b_isolated_raw_import as p28

EXPECTED = {
    "raw": 20,
    "core_four": 18,
    "xg_usable": 8,
    "xg_zero_pair_quarantine": 1,
    "stats_values": 376,
    "conflict_fields": 1,
}
CORE = ("shots", "shots_on_goal", "corners", "possession")
EXPECTED_QUARANTINE_CANONICAL_HINT = 1506153


class P29Error(RuntimeError):
    pass


def ensure(ok, msg):
    if not ok:
        raise P29Error(msg)


def check_snapshot(rec, snap):
    """Compare the database observation to the *immutable* P27 record.

    No noncanonical JSON serializations can hide a payload/hash discrepancy.
    """
    stored = p28.storage_fields(rec)
    attrs = (
        "capability", "phase", "endpoint", "request_key", "request_params",
        "external_match_id", "fetched_at", "content_sha256", "payload",
        "collector_version", "schema_version", "semantic_status", "metadata",
        "payload_size_bytes", "http_status",
    )
    for name in attrs:
        ensure(getattr(snap, name) == stored[name],
               f"RAW {rec['external_match_id']}: {name} drift in PostgreSQL")
    ensure(snap.fetch_run_id is None,
           f"RAW {rec['external_match_id']}: unexpected fetch_run")
    ensure(snap.external_match_id == str(snap.payload["data"]["match_id"]),
           f"RAW {rec['external_match_id']}: external identity drift")
    ensure(p28.sha_bytes(p28.json_bytes(snap.payload)) == rec["content_sha256"],
           f"RAW {rec['external_match_id']}: stored payload SHA mismatch")
    ensure(snap.metadata.get("production_safe") is False and
           snap.metadata.get("product_use") is False and
           snap.metadata.get("model_use") is False and
           snap.metadata.get("identity_gate") == "VALID_RESEARCH_PAIR_NOT_SAFE",
           f"RAW {rec['external_match_id']}: forbidden promotion metadata")


def summarize_normalizer(records, snapshots, normalizer):
    """Inspect already-loaded ORM objects with pure P26 normalization.

    `records` and `snapshots` are keyed by request_key. Pure and easily tested.
    """
    ensure(len(records) == len(snapshots) == EXPECTED["raw"],
           "exactly 20 distinct research rows are required")
    ensure(set(records) == set(snapshots), "DB request_key set differs from P27")
    counts = Counter()
    quarantined = []
    field_cover = Counter()
    for key, rec in records.items():
        snap = snapshots[key]
        check_snapshot(rec, snap)
        output = normalizer(snap.payload)
        # P27 computed these lists with the same audited P26 normalizer.
        ensure(sorted(output.stats) == rec["metadata"]["recognized_stat_keys"],
               f"RAW {rec['external_match_id']}: normalized stat keys drift")
        ensure(sorted(output.conflicts) == rec["metadata"]["conflict_keys"],
               f"RAW {rec['external_match_id']}: conflict keys drift")
        has_core = all(f"{side}_{field}" in output.stats
                       for field in CORE for side in ("home", "away"))
        has_xg = all(f"{side}_xg" in output.stats for side in ("home", "away"))
        has_q = output.conflicts.get("xg", {}).get("reason") == (
            "XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE")
        ensure(not (has_xg and has_q),
               f"RAW {rec['external_match_id']}: xG simultaneously usable/quarantined")
        ensure(bool(rec["metadata"]["xg_zero_pair_quarantine"]) == has_q,
               f"RAW {rec['external_match_id']}: xG quarantine metadata mismatch")
        counts["raw"] += 1
        counts["core_four"] += int(has_core)
        counts["xg_usable"] += int(has_xg)
        counts["xg_zero_pair_quarantine"] += int(has_q)
        counts["stats_values"] += len(output.stats)
        counts["conflict_fields"] += len(output.conflicts)
        for field in output.stats:
            field_cover[field] += 1
        if has_q:
            quarantined.append(rec["metadata"]["canonical_id_research_hint"])
    for k, n in EXPECTED.items():
        ensure(counts[k] == n, f"normalized count drift: {k} {counts[k]} != {n}")
    ensure(quarantined == [EXPECTED_QUARANTINE_CANONICAL_HINT],
           f"unexpected research xG quarantine matches {quarantined}")
    return dict(counts), quarantined, dict(sorted(field_cover.items()))


def assert_isolated_empty_downstream(provider):
    from provider_data.models import (
        ProviderMatchLink,
        ProviderMatchStatisticsObservation,
        ProviderNormalizationAttempt,
        ProviderProductProjection,
    )
    checks = {
        "provider_match_links": ProviderMatchLink.objects.filter(provider=provider).count(),
        "provider_stats_observations": ProviderMatchStatisticsObservation.objects.filter(
            provider=provider).count(),
        "provider_normalization_attempts": ProviderNormalizationAttempt.objects.filter(
            snapshot__provider=provider).count(),
        # This fresh isolated DB must have no product projections whatsoever.
        "isolated_db_product_projections": ProviderProductProjection.objects.count(),
    }
    for key, n in checks.items():
        ensure(n == 0, f"unexpected downstream activity: {key}={n}")
    return checks


def main():
    research_root = Path(os.environ.get("P28_RESEARCH_ROOT",
                                         "/data/projects/football_predictor")).resolve()
    provider_root = Path(os.environ.get("P28_PROVIDER_WORKTREE",
                                         "/tmp/magicscore-provider-pipeline-v2")).resolve()
    rows, manifest = p28.read_pack(research_root)
    root, required_env = p28.validate_provider_code(provider_root)
    ensure(manifest["pack_sha256"] == p28.EXPECTED_PACK_SHA,
           "unexpected immutable P27 pack")
    # The P28B gate validates declared and *actual* PostgreSQL DB/role/host.
    Provider, ProviderRawSnapshot, db_config = p28.setup_django(root, required_env)
    from django.db import connection, transaction
    from provider_data.models import ProviderCapabilityCode
    from provider_data.normalizers.registry import get_normalizer

    version, normalizer = get_normalizer(
        "live_football_api", ProviderCapabilityCode.TEAM_MATCH_STATS)
    ensure(version == p28.EXPECTED_FROZEN_SCHEMA_VERSION,
           "installed normalizer version changed")
    ensure(getattr(normalizer, "__module__", "") ==
           "provider_data.normalizers.live_football_api",
           "normalizer registry points to unexpected implementation")
    records = {rec["request_key"]: rec for rec in rows}
    ensure(len(records) == 20, "duplicate frozen pack keys")

    # A PostgreSQL-enforced READ ONLY transaction; no application writes possible.
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SHOW transaction_read_only")
            ensure(cursor.fetchone()[0] == "on", "transaction is not READ ONLY")
            cursor.execute("SELECT current_database(), current_user")
            db_actual, user_actual = cursor.fetchone()
            ensure(db_actual == p28.EXPECTED_ISOLATED_DB and
                   user_actual == p28.EXPECTED_ISOLATED_ROLE,
                   "wrong database/role inside read-only transaction")
        provider = Provider.objects.get(slug="live_football_api")
        ensure(provider.is_enabled is False, "LFA provider unexpectedly enabled")
        loaded = list(ProviderRawSnapshot.objects.filter(provider=provider).order_by("pk"))
        ensure(len(loaded) == 20, f"unexpected LFA RAW count {len(loaded)}")
        snapshots = {snap.request_key: snap for snap in loaded}
        ensure(len(snapshots) == len(loaded), "duplicate imported request_key")
        counts, quarantined, field_cover = summarize_normalizer(
            records, snapshots, normalizer)
        downstream = assert_isolated_empty_downstream(provider)

    print("LFA P29 — ISOLATED ORM SHADOW REPLAY / READ ONLY")
    print("DATABASE", db_config["NAME"], "USER", p28.EXPECTED_ISOLATED_ROLE)
    print("P27_PACK_SHA256", manifest["pack_sha256"])
    print("P26_NORMALIZER_SHA256", p28.EXPECTED_NORMALIZER_SHA)
    print("NORMALIZER_VERSION", version)
    print("COUNTS", counts)
    print("XG_ZERO_PAIR_QUARANTINE", quarantined)
    print("DOWNSTREAM", downstream)
    print("FIELD_COVERAGE", field_cover)
    print("P29 ORM SHADOW VALIDATED / POSTGRES TRANSACTION READ ONLY")
    print("HTTP 0 / DB WRITES 0 / MATCH_LINKS 0 / SAFE 0 / PRODUCT 0 / MODEL 0")


if __name__ == "__main__":
    try:
        main()
    except (P29Error, LookupError, ValueError, OSError) as exc:
        raise SystemExit(f"STOP: {type(exc).__name__}: {exc}") from None
