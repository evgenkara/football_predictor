#!/usr/bin/env python3
"""P28: strict, default read-only staging preflight; optionally import frozen LFA RAW
into an *isolated* Django database whose name ends in '_lfa_shadow'.

From /data/projects/football_predictor:
  python -B scripts/provider_audits/lfa_p28_isolated_raw_import.py --preflight
  # Configure a SEPARATE research DB in the provider worktree's environment first:
  python -B scripts/provider_audits/lfa_p28_isolated_raw_import.py --db-plan
  # --apply additionally requires an explicit token and exact pack hash acknowledgement.

No API calls, no ProviderMatchLink creation, no normalization/replay,
no observation/product/model writes. Existing production databases are rejected.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.dont_write_bytecode = True

EXPECTED_PACK_SHA = "0a16f6e483c7dd82d1d4a607e475711b047ae343f53ad027cd02b16df16577f9"
EXPECTED_COHORT_SHA = "10a22cbfc10b40818fd2d7b70b09d3cea68374a0dd46007836810e814cec30c3"
EXPECTED_NORMALIZER_SHA = "cc64565bc6d1e03cc4f442fac740e29064f0719bb9c1d7947392bc34e725039e"
RESEARCH_STAGE = Path("artifacts/provider_audits/lfa_p0_20261010T112604/") / (
    "p19_paired_shadow_v1/p27_lfa_raw_import_stage_v1")
EXPECTED_MODEL_FIELDS = {
    "provider", "capability", "phase", "endpoint", "request_key",
    "request_params", "external_match_id", "fetched_at", "content_sha256",
    "payload", "collector_version", "schema_version", "semantic_status", "metadata",
}
ISOLATED_SUFFIX = "_lfa_shadow"
ATTESTATION = "I_CONFIRM_ISOLATED_LFA_RESEARCH_DATABASE"
# P28B: P27's schema_version is the *normalizer* version (33 chars).
# The ProviderRawSnapshot.schema_version DB field permits only 32 chars.
# Keep P27 byte-for-byte immutable; store a short RAW format identifier
# and preserve the full P27 value under research metadata.
EXPECTED_FROZEN_SCHEMA_VERSION = "live_football_api_stats_shadow_v1"
DB_RAW_SCHEMA_VERSION = "lfa_match_details_raw_v1"
EXPECTED_ISOLATED_DB = "magicscore_lfa_shadow"
EXPECTED_ISOLATED_ROLE = "magicscore_lfa_research"


def require(ok, why):
    if not ok:
        raise SystemExit("STOP: " + why)


def sha_bytes(blob):
    return hashlib.sha256(blob).hexdigest()


def json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def utc_timestamp(value):
    require(isinstance(value, str), "fetched_at must be a string")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise SystemExit("STOP: invalid fetched_at") from None
    require(dt.tzinfo is not None and dt.utcoffset() is not None,
            "fetched_at lacks explicit timezone")
    return dt


def check_record(row):
    require(isinstance(row, dict), "RAW record must be a dictionary")
    require(row.get("storage_target") == "provider_data.ProviderRawSnapshot",
            "unexpected RAW storage target")
    require(row.get("provider_slug") == "live_football_api" and
            row.get("capability") == "team_match_stats" and
            row.get("phase") == "postmatch", "unexpected provider/capability/phase")
    require(row.get("semantic_status") == "success", "unsuccessful RAW")
    require(row.get("endpoint") == "/api/v1/live_match_details", "unexpected endpoint")
    data = row.get("payload", {}).get("data")
    require(row.get("payload", {}).get("success") is True and isinstance(data, dict),
            "LFA payload not successful")
    native_id = str(data.get("match_id") or "")
    require(native_id and native_id == str(row.get("external_match_id")),
            "provider-native ID mismatch")
    require(row.get("request_params") == {"match_id": native_id, "lang": "en"},
            "request params mismatch")
    raw_sha = sha_bytes(json_bytes(row["payload"]))
    require(raw_sha == row.get("content_sha256"), "RAW content SHA mismatch")
    require(row.get("request_key") == f"lfa:p19:{native_id}:{raw_sha[:16]}",
            "RAW idempotency key mismatch")
    metadata = row.get("metadata", {})
    require(isinstance(metadata, dict) and
            metadata.get("purpose") == "RESEARCH_ONLY_FROZEN_RAW" and
            metadata.get("identity_gate") == "VALID_RESEARCH_PAIR_NOT_SAFE" and
            metadata.get("production_safe") is False and
            metadata.get("product_use") is False and
            metadata.get("model_use") is False,
            "research admission gate changed")
    require(metadata.get("cohort_sha256") == EXPECTED_COHORT_SHA,
            "cohort does not match frozen P19")
    require(metadata.get("normalizer_version") == EXPECTED_FROZEN_SCHEMA_VERSION,
            "normalizer version mismatch")
    require(row.get("schema_version") == EXPECTED_FROZEN_SCHEMA_VERSION,
            "unexpected frozen P27 schema label")
    require(metadata.get("receipt_sha256") == raw_sha,
            "receipt provenance SHA mismatch")
    require(metadata.get("kickoff_timezone_assumption") == "UTC_PROVISIONAL",
            "unexpected kickoff time assurance")
    require(metadata.get("wave") in ("P20", "P21"), "unknown wave")
    utc_timestamp(row.get("fetched_at_utc"))
    return native_id


def read_pack(research_root):
    stage = Path(research_root).resolve() / RESEARCH_STAGE
    pack_file = stage / "lfa_verified_raw.jsonl"
    manifest_file = stage / "manifest.json"
    require(pack_file.is_file() and manifest_file.is_file(),
            f"missing P27 pack/manifest in {stage}")
    blob = pack_file.read_bytes()
    digest = sha_bytes(blob)
    require(digest == EXPECTED_PACK_SHA,
            f"P27 pack SHA drift: {digest}")
    try:
        manifest = json.loads(manifest_file.read_bytes())
    except (json.JSONDecodeError, UnicodeError):
        raise SystemExit("STOP: malformed P27 manifest") from None
    require(manifest.get("format") == "LFA_P27_VERIFIED_RESEARCH_RAW_V1" and
            manifest.get("pack_sha256") == EXPECTED_PACK_SHA and
            manifest.get("cohort_sha256") == EXPECTED_COHORT_SHA and
            manifest.get("normalizer_sha256") == EXPECTED_NORMALIZER_SHA and
            manifest.get("research_only") is True and
            manifest.get("production_safe") is False and
            manifest.get("django_writes") is False and
            manifest.get("packet_count") == 20,
            "P27 immutable manifest contract mismatch")
    require(blob.endswith(b"\n"), "P27 JSONL lacks final newline")
    lines = blob.splitlines()
    require(len(lines) == 20, "P27 must contain exactly 20 RAW rows")
    try:
        rows = [json.loads(line) for line in lines]
    except (json.JSONDecodeError, UnicodeError):
        raise SystemExit("STOP: malformed RAW JSONL") from None
    require(blob == b"".join(json_bytes(x) + b"\n" for x in rows),
            "P27 JSONL canonical bytes mismatch")
    ids = [check_record(x) for x in rows]
    req_keys = [x["request_key"] for x in rows]
    require(len(set(ids)) == len(set(req_keys)) == 20,
            "repeated provider-native ID / idempotency key")
    require(ids == manifest.get("external_ids") and
            [x["content_sha256"] for x in rows] == manifest.get("payload_hashes"),
            "P27 manifest row identities/hashes mismatch")
    counts = manifest.get("counts") or {}
    require(counts.get("pairs_normalized") == 20 and
            counts.get("core_four") == 18 and
            counts.get("xg_usable") == 8 and
            counts.get("xg_zero_pair_quarantine") == 1 and
            counts.get("value_mismatches_vs_P25") == 0,
            "P27 validated counters changed")
    return rows, manifest


def find_env_dependencies(settings_file):
    source = Path(settings_file).read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(settings_file))
    keys = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute):
            if (isinstance(node.value.value, ast.Name) and
                node.value.value.id == "os" and node.value.attr == "environ"):
                if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                    keys.add(node.slice.value)
    return sorted(keys)


def validate_provider_code(provider_root):
    root = Path(provider_root).resolve()
    model_path = root / "provider_data/models.py"
    norm_path = root / "provider_data/normalizers/live_football_api.py"
    registry_path = root / "provider_data/normalizers/registry.py"
    settings_path = root / "config/settings.py"
    require(all(p.is_file() for p in (model_path, norm_path, registry_path, settings_path)),
            "provider worktree lacks required Django model/normalizer/settings files")
    require(sha_bytes(norm_path.read_bytes()) == EXPECTED_NORMALIZER_SHA,
            "installed P26 normalizer differs from audited SHA")
    source = registry_path.read_text(encoding="utf-8")
    require(source.count('("live_football_api", ProviderCapabilityCode.TEAM_MATCH_STATS)') == 1,
            "P26 normalizer registration not exactly once")
    tree = ast.parse(model_path.read_text(encoding="utf-8"), filename=str(model_path))
    models = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
    require("ProviderRawSnapshot" in models and "Provider" in models,
            "provider_data model contracts not found")
    # Runtime ._meta validation is performed during --db-plan and --apply.
    env_required = find_env_dependencies(settings_path)
    return root, env_required


def is_isolated_db_name(name):
    return (isinstance(name, str) and bool(re.fullmatch(r"[a-z][a-z0-9_]{5,62}", name))
            and name.endswith(ISOLATED_SUFFIX)
            and not any(s in name for s in ("production", "_prod", "_live")))


def database_gate(settings_env, db_name):
    require(is_isolated_db_name(db_name),
            f"DB_NAME must be an isolated research database ending {ISOLATED_SUFFIX}")
    require(db_name == settings_env.get("P28_TARGET_DB_NAME"),
            "P28_TARGET_DB_NAME must exactly match DB_NAME")


def setup_django(root, env_required):
    missing = [k for k in env_required if not os.environ.get(k)]
    require(not missing, "missing required Django environment keys: " + ", ".join(missing))
    database_gate(os.environ, os.environ.get("DB_NAME", ""))
    sys.path.insert(0, str(root))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django
    django.setup()
    from django.conf import settings
    from django.db import connection
    from provider_data.models import Provider, ProviderRawSnapshot
    db_conf = settings.DATABASES["default"]
    database_gate({"P28_TARGET_DB_NAME": os.environ["P28_TARGET_DB_NAME"]},
                  db_conf["NAME"])
    require(db_conf["ENGINE"].endswith("postgresql"),
            "P28 only supports explicitly isolated PostgreSQL")
    require(db_conf["NAME"] == EXPECTED_ISOLATED_DB and
            db_conf["USER"] == EXPECTED_ISOLATED_ROLE and
            db_conf.get("HOST") in ("127.0.0.1", "localhost"),
            "P28B requires the confirmed local LFA research database and role")
    have = {field.name for field in ProviderRawSnapshot._meta.get_fields()}
    require(EXPECTED_MODEL_FIELDS <= have,
            f"ProviderRawSnapshot schema missing fields: {sorted(EXPECTED_MODEL_FIELDS - have)}")
    table = ProviderRawSnapshot._meta.db_table
    table_provider = Provider._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database(), current_user")
        actual_db, actual_role = cursor.fetchone()
        require(actual_db == EXPECTED_ISOLATED_DB and
                actual_role == EXPECTED_ISOLATED_ROLE,
                "actual PostgreSQL connection is not the isolated research DB/role")
        tables = set(connection.introspection.table_names(cursor))
    require(table in tables and table_provider in tables,
            "isolated DB lacks provider_data tables; migrate isolated DB separately")
    return Provider, ProviderRawSnapshot, db_conf


def inspect_existing(rows, Provider, ProviderRawSnapshot):
    qs = Provider.objects.filter(slug="live_football_api")
    require(qs.count() <= 1, "duplicate LFA provider registry rows")
    provider = qs.first()
    existing, new = 0, 0
    for rec in rows:
        if provider is None:
            new += 1
            continue
        snaps = ProviderRawSnapshot.objects.filter(provider=provider,
                                                  request_key=rec["request_key"])
        n = snaps.count()
        require(n <= 1, f"duplicate existing request_key {rec['request_key']}")
        if not n:
            new += 1
        else:
            obj = snaps.first()
            require(obj.content_sha256 == rec["content_sha256"] and
                    obj.external_match_id == rec["external_match_id"] and
                    obj.payload == rec["payload"] and
                    obj.schema_version == DB_RAW_SCHEMA_VERSION and
                    obj.metadata.get("frozen_schema_version") == rec["schema_version"] and
                    obj.metadata.get("identity_gate") == "VALID_RESEARCH_PAIR_NOT_SAFE",
                    f"existing RAW mismatch {rec['external_match_id']}")
            existing += 1
    return provider, existing, new


def storage_fields(rec):
    """Map an immutable P27 row to database-safe RAW fields, without editing P27."""
    metadata = dict(rec["metadata"])
    metadata["frozen_schema_version"] = rec["schema_version"]
    return {
        "capability": rec["capability"],
        "phase": rec["phase"],
        "endpoint": rec["endpoint"],
        "request_key": rec["request_key"],
        "request_params": rec["request_params"],
        "external_match_id": rec["external_match_id"],
        "fetched_at": utc_timestamp(rec["fetched_at_utc"]),
        "content_sha256": rec["content_sha256"],
        "payload": rec["payload"],
        "collector_version": rec["collector_version"],
        "schema_version": DB_RAW_SCHEMA_VERSION,
        "semantic_status": rec["semantic_status"],
        "metadata": metadata,
        "payload_size_bytes": len(json_bytes(rec["payload"])),
        "http_status": 200,
    }


def validate_db_field_lengths(rows, Provider, ProviderRawSnapshot):
    """Validate *every* target CharField before opening the write transaction."""
    provider_slug = "live_football_api"
    pf = Provider._meta.get_field("slug")
    require(pf.max_length is None or len(provider_slug) <= pf.max_length,
            "provider slug exceeds PostgreSQL max_length")
    for index, rec in enumerate(rows):
        for name, value in storage_fields(rec).items():
            field = ProviderRawSnapshot._meta.get_field(name)
            max_length = getattr(field, "max_length", None)
            if max_length is not None and isinstance(value, str):
                require(len(value) <= max_length,
                        f"P28B row {index} field {name} length {len(value)} exceeds max {max_length}")
    return True


def apply_rows(rows, Provider, ProviderRawSnapshot):
    # Pre-validate the complete batch, including the formerly overflowing
    # schema_version, before any provider/snapshot insert can occur.
    validate_db_field_lengths(rows, Provider, ProviderRawSnapshot)
    from django.db import transaction
    with transaction.atomic():
        provider, before, new = inspect_existing(rows, Provider, ProviderRawSnapshot)
        if provider is None:
            fields = {f.name for f in Provider._meta.get_fields()}
            defaults = {"name": "Live Football API (research)"}
            if "is_enabled" in fields:
                defaults["is_enabled"] = False
            provider = Provider.objects.create(slug="live_football_api", **defaults)
        else:
            if hasattr(provider, "is_enabled"):
                require(not provider.is_enabled,
                        "existing LFA provider is enabled; research import blocked")
        created = 0
        for rec in rows:
            if ProviderRawSnapshot.objects.filter(provider=provider,
                                                  request_key=rec["request_key"]).exists():
                continue
            obj = ProviderRawSnapshot(provider=provider, **storage_fields(rec))
            obj.save(force_insert=True)
            created += 1
        _, checked, pending = inspect_existing(rows, Provider, ProviderRawSnapshot)
        require(checked == 20 and pending == 0,
                "post-insert verification incomplete; rolling back")
    return before, created


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--preflight", action="store_true")
    group.add_argument("--db-plan", action="store_true")
    group.add_argument("--apply", action="store_true")
    parser.add_argument("--ack-pack-sha", default="")
    args = parser.parse_args(argv)
    research_root = Path(os.environ.get("P28_RESEARCH_ROOT", Path.cwd())).resolve()
    provider_root = Path(os.environ.get("P28_PROVIDER_WORKTREE",
                                        "/tmp/magicscore-provider-pipeline-v2"))
    rows, manifest = read_pack(research_root)
    root, required_env = validate_provider_code(provider_root)
    print("LFA P28 — ISOLATED RAW IMPORT GATE")
    print("FROZEN_PACK_SHA256", manifest["pack_sha256"])
    print("FROZEN_RAW", len(rows), "NORMALIZER_SHA256", EXPECTED_NORMALIZER_SHA)
    print("PROVIDER_WORKTREE", root)
    print("SETTINGS_REQUIRED_KEYS", required_env)
    print("ENV_MISSING_KEYS", [k for k in required_env if not os.environ.get(k)])
    print("DB_NAME_ISOLATED", is_isolated_db_name(os.environ.get("DB_NAME", "")))
    if args.preflight:
        print("PREFLIGHT_OK / NO DJANGO / NO DB / NO HTTP / NO WRITES")
        print("NEXT: configure an isolated PostgreSQL database ending '_lfa_shadow' before --db-plan")
        return 0
    if args.apply:
        require(args.ack_pack_sha == EXPECTED_PACK_SHA,
                "--apply requires --ack-pack-sha with exact frozen P27 digest")
        require(os.environ.get("P28_RESEARCH_DB_ATTEST") == ATTESTATION,
                "P28_RESEARCH_DB_ATTEST must acknowledge isolated LFA database")
    Provider, ProviderRawSnapshot, conf = setup_django(root, required_env)
    validate_db_field_lengths(rows, Provider, ProviderRawSnapshot)
    provider, existing, pending = inspect_existing(rows, Provider, ProviderRawSnapshot)
    print("DATABASE_NAME", conf["NAME"])
    print("DB_RAW_SCHEMA_VERSION", DB_RAW_SCHEMA_VERSION,
          "FROZEN_NORMALIZER_VERSION", EXPECTED_FROZEN_SCHEMA_VERSION)
    print("FIELD_LENGTH_PREFLIGHT_OK", len(rows))
    print("PROVIDER_EXISTS", provider is not None,
          "PROVIDER_ENABLED", getattr(provider, "is_enabled", False) if provider else False)
    print("ALREADY_IMPORTED", existing, "PENDING", pending)
    if not args.apply:
        print("DB_PLAN_READ_ONLY / NO HTTP / NO WRITES")
        return 0
    previous, inserted = apply_rows(rows, Provider, ProviderRawSnapshot)
    print("ISOLATED_IMPORT_OK", "EXISTING", previous, "INSERTED", inserted)
    print("MATCH_LINK_WRITES 0 / NORMALIZED_OBSERVATIONS 0 / PRODUCT 0 / MODEL 0 / SAFE 0 / HTTP 0")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"STOP: {type(exc).__name__}: {exc}") from None
