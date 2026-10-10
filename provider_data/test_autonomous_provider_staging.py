from __future__ import annotations

import json
import tempfile
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts.provider_research.autonomous_provider_staging import (
    DEFAULT_CONFIG,
    REQUIRED_PROVIDERS,
    initialize_campaign,
    load_config,
    load_env,
    provider_statuses,
    quality_report,
    request_fingerprint,
    request_plan,
    run_tick,
    sanitized_headers,
)


NOW = datetime(2026, 10, 10, 12, tzinfo=timezone.utc)


class AutonomousProviderStagingTests(TestCase):
    def test_config_has_every_provider_and_bounded_campaign(self):
        config = load_config(DEFAULT_CONFIG)
        self.assertEqual(set(config["providers"]), REQUIRED_PROVIDERS)
        self.assertEqual(config["campaign"]["duration_hours"], 72)
        self.assertLessEqual(config["campaign"]["max_requests_per_run"], 25)
        self.assertEqual(config["providers"]["oddspapi"]["mode"], "oddspapi_canary")
        self.assertEqual(config["providers"]["oddspapi"]["max_requests_total"], 5)

    def test_env_parser_does_not_execute_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("TOKEN=$(touch /tmp/nope)\nQ='safe value'\n", encoding="utf-8")
            self.assertEqual(load_env(path), {"TOKEN": "$(touch /tmp/nope)", "Q": "safe value"})

    def test_statuses_fail_closed_before_goal_cutoff_and_without_credentials(self):
        config = load_config(DEFAULT_CONFIG)
        statuses = provider_statuses(config, {}, {}, NOW)
        self.assertEqual(statuses["goal_api"]["status"], "BLOCKED")
        self.assertIn(statuses["goal_api"]["blocker"], {"credential_missing", "utc_cutoff_not_reached"})
        self.assertEqual(statuses["bsd_football"]["blocker"], "credential_missing")
        self.assertEqual(statuses["oddspapi"]["blocker"], "credential_missing")
        self.assertEqual(statuses["api_football"]["status"], "REUSE_PRODUCTION")

    def test_active_goal_production_timer_blocks_staging_http(self):
        config = load_config(DEFAULT_CONFIG)
        timers = {"magicscore-goal.timer": {"ActiveState": "active"}}
        statuses = provider_statuses(config, {"GOAL_API_KEY": "present"}, timers, datetime(2026, 10, 12, tzinfo=timezone.utc))
        self.assertEqual(statuses["goal_api"]["status"], "BLOCKED")
        self.assertIn("production_timer_active", statuses["goal_api"]["blocker"])

    def test_oddspapi_remains_runtime_gated_even_with_credential(self):
        config = load_config(DEFAULT_CONFIG)
        statuses = provider_statuses(config, {"ODDSPAPI_API_KEY": "present"}, {}, NOW)
        self.assertEqual(statuses["oddspapi"]["status"], "RUNTIME_GATED")
        self.assertEqual(
            statuses["oddspapi"]["blocker"],
            "shared_quota_confirmation_required_before_http",
        )

    def test_headers_are_allowlisted_and_request_dedupe_is_slot_scoped(self):
        headers = sanitized_headers({"Authorization": "secret", "X-RateLimit-Remaining": "9"})
        self.assertEqual(headers, {"x-ratelimit-remaining": "9"})
        first = request_fingerprint("bsd_football", "https://example.test", 10)
        self.assertEqual(first, request_fingerprint("bsd_football", "https://example.test", 10))
        self.assertNotEqual(first, request_fingerprint("bsd_football", "https://example.test", 11))

    def test_jleague_plan_uses_frozen_manifest_without_j1_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "artifacts/provider_forensics/jleague_sfms02_backfill_manifest_v1.json"
            target.parent.mkdir(parents=True)
            target.write_text(json.dumps({"rows": [{
                "match_card_id": "123", "external_match_id": "j2:2025:123",
                "tournament": "J2 League", "kickoff": "2025-01-01T00:00:00Z",
            }]}), encoding="utf-8")
            plan = request_plan("jleague_manifest", slot=0, production_root=root)
            self.assertEqual(len(plan), 1)
            self.assertEqual(plan[0]["scope"], {"league": "J2 League", "year": "2025"})
            self.assertNotIn("J1", json.dumps(plan))

    def test_campaign_deadline_is_exactly_72_hours_and_idempotent(self):
        config = load_config(DEFAULT_CONFIG)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            state = initialize_campaign(config, output, NOW, "test-operator")
            self.assertEqual(state["deadline_utc"], "2026-10-13T12:00:00Z")
            self.assertEqual(initialize_campaign(config, output, NOW, "other"), state)

    def test_quality_keeps_raw_normalized_and_admitted_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            ledger = output / "audit/request_ledger.ndjson"
            ledger.parent.mkdir(parents=True)
            ledger.write_text(json.dumps({
                "provider": "jleague_official", "attempted_at": "2026-10-10T12:00:00Z",
                "http_status": 200, "error": "", "external_ids": ["1"],
                "capability": "sfms02", "raw_usable": True, "normalized": True,
                "production_admitted": False,
                "quality": {"usable": True, "statistics_fields": 4, "lineup_players": 30, "events": 8, "xg_present": False},
            }) + "\n", encoding="utf-8")
            statuses = {provider: {"status": "READY", "blocker": ""} for provider in REQUIRED_PROVIDERS}
            report = quality_report(output, NOW, statuses)
            row = report["providers"]["jleague_official"]
            self.assertEqual((row["raw_responses"]["staging_today"], row["normalized_responses"], row["production_admitted_responses"]), (1, 1, 0))
            self.assertEqual(row["canonical_identity"]["independently_verified"], 0)

    def test_dry_run_plans_but_does_not_write_request_ledger(self):
        config = load_config(DEFAULT_CONFIG)
        env = {"BSD_API_KEY": "x", "HIGHLIGHTLY_API_KEY": "x", "GOAL_API_KEY": "x", "ODDSPAPI_API_KEY": "x"}
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            initialize_campaign(config, output, NOW, "test")
            args = Namespace(
                execute=False, production_root=Path(directory), env_file=Path("/dev/null"), http_timeout=1.0,
            )
            with patch("scripts.provider_research.autonomous_provider_staging.production_schedule_snapshot", return_value={}):
                cycle = run_tick(args, config, env, output, NOW)
            self.assertEqual(cycle["requests"], 0)
            self.assertFalse((output / "audit/request_ledger.ndjson").exists())
            self.assertEqual(cycle["providers"]["bsd_football"]["status"], "PLANNED")

    def test_systemd_unit_is_staging_only_and_not_self_enabling(self):
        service = (Path(__file__).parents[1] / "deploy/systemd/magicscore-provider-staging-v1.service").read_text(encoding="utf-8")
        timer = (Path(__file__).parents[1] / "deploy/systemd/magicscore-provider-staging-v1.timer").read_text(encoding="utf-8")
        self.assertIn("ProtectSystem=strict", service)
        self.assertIn("ReadWritePaths=/data/staging/magicscore_provider_autonomous_v1", service)
        self.assertNotIn("systemctl", service)
        self.assertNotIn("Persistent=true", timer)
