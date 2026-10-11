import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scripts.provider_research.bsd_targeted_enrichment import (
    COLLECTOR_VERSION,
    SafetyError,
    SharedQuotaGuard,
    build_plan,
    capability_would_increment,
    evaluate_payload,
    execute_one,
    freeze_manifest,
    provider_quota,
    refresh_quota_confirmation,
    recovery_completed,
    request_id,
    sha256,
    verify_manifest,
)


NOW = datetime(2026, 10, 11, 12, tzinfo=timezone.utc)


def candidate(**changes):
    row = {
        "canonical_match_id": 10,
        "bsd_event_id": "20",
        "api_football_fixture_id": "30",
        "kickoff_utc": "2026-10-10T12:00:00Z",
        "home_team": "Home",
        "away_team": "Away",
        "identity": {
            "is_safe": True,
            "is_verified": False,
            "identity_version": "bsd_global_identity_v3",
            "provenance": {
                "resolution_method": "exact",
                "direct_score": 1.0,
                "reverse_score": 0.2,
                "margin": 0.8,
                "kickoff_delta_seconds": 0,
            },
        },
        "api_football_gaps": {
            "statistics": True, "xg": True,
            "lineups": False, "events": True,
        },
        "api_football_player_stats_gap": True,
        "bsd_evidence": {
            name: {"available": False, "incremental": False}
            for name in ("statistics", "lineups", "player_stats", "events")
        },
    }
    row.update(changes)
    return row


def manifest(row=None):
    return freeze_manifest(
        {"source": {"mode": "read_only"}, "candidates": [row or candidate()]},
        now=NOW,
    )


class CandidateSafetyTests(unittest.TestCase):
    def test_only_safe_settled_mappings_freeze(self):
        value = manifest()
        verify_manifest(value, now=NOW)
        self.assertEqual(value["candidates"][0]["bsd_event_id"], "20")
        unsafe = candidate(identity={
            "is_safe": False, "identity_version": "v1",
            "provenance": {"method": "exact"},
        })
        with self.assertRaisesRegex(SafetyError, "unsafe"):
            manifest(unsafe)

    def test_manifest_is_tamper_evident_and_requires_a_gap(self):
        value = manifest()
        value["candidates"][0]["bsd_event_id"] = "21"
        with self.assertRaisesRegex(SafetyError, "digest mismatch"):
            verify_manifest(value, now=NOW)
        no_gap = candidate(api_football_gaps={
            "statistics": False, "xg": False,
            "lineups": False, "events": False,
        })
        with self.assertRaisesRegex(SafetyError, "no API-Football gap"):
            manifest(no_gap)

    def test_offline_evidence_precedes_http_and_deduplicates(self):
        row = candidate()
        row["bsd_evidence"]["statistics"] = {
            "available": True, "incremental": True,
            "semantic_status": "success", "snapshot_id": 7,
            "content_sha256": "a" * 64, "xg_present": True,
        }
        value = manifest(row)
        completed = {request_id(row, "events")}
        plan = build_plan(value, completed)
        self.assertEqual(
            [item["capability"] for item in plan["offline_reuse"]],
            ["statistics"],
        )
        self.assertEqual(
            [item["capability"] for item in plan["http_queue"]],
            ["player_stats"],
        )


class PayloadTests(unittest.TestCase):
    def test_xg_requires_actual_values_from_both_sides(self):
        actual = evaluate_payload("statistics", {
            "xg_estimated": False,
            "stats": {
                "home": {"expected_goals": 0.0, "total_shots": 1},
                "away": {"expected_goals": 1.2, "total_shots": 3},
            }
        })
        estimated = evaluate_payload("statistics", {
            "stats": {
                "home": {"xg": {"estimated": 0.4}},
                "away": {"xg": {"estimated": 0.8}},
            }
        })
        self.assertTrue(actual["xg_present"])
        self.assertFalse(estimated["xg_present"])
        self.assertFalse(estimated["useful"])
        self.assertTrue(
            capability_would_increment(candidate(), "statistics", actual)
        )

    def test_numeric_xg_without_explicit_actual_marker_is_rejected(self):
        unresolved = evaluate_payload("statistics", {
            "stats": {
                "home": {"expected_goals": 0.7},
                "away": {"expected_goals": 1.1},
            },
        })
        estimated = evaluate_payload("statistics", {
            "xg_estimated": True,
            "stats": {
                "home": {"expected_goals": 0.7},
                "away": {"expected_goals": 1.1},
            },
        })
        self.assertFalse(unresolved["xg_present"])
        self.assertFalse(estimated["xg_present"])

    def test_explicit_capability_quality_and_errors(self):
        lineup = evaluate_payload("lineups", {
            "lineups": {
                "home": {"players": [{}] * 11},
                "away": {"players": [{}] * 11},
            }
        })
        events = evaluate_payload("events", {
            "incidents": [{"type": "goal"}, {"minute": 9}]
        })
        players = evaluate_payload("player_stats", {
            "player_stats": [{"shots": 0}]
        })
        self.assertTrue(lineup["quality"]["complete_both_sides"])
        self.assertEqual(events["quality"]["rejected_events"], 1)
        self.assertEqual(players["item_count"], 1)
        self.assertEqual(
            evaluate_payload("statistics", {}, 429)["semantic_status"],
            "rate_limited",
        )


class QuotaAndRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "audit").mkdir()
        (self.root / ".scheduler.lock").touch()
        (self.root / "audit" / "request_ledger.ndjson").touch()
        self.confirmation = self.root / "quota.json"

    def tearDown(self):
        self.temp.cleanup()

    def write_confirmation(self, **changes):
        value = {
            "provider": "bsd_football",
            "utc_date": "2026-10-11",
            "staging_daily_allowance": 4,
            "account_limit": 7500,
            "confirmed_remaining": 100,
            "observed_at": "2026-10-11T07:00:00Z",
            "protective_reserve": 10,
            "expires_at": "2026-10-12T00:00:00Z",
            "cross_process_ledger": str(
                self.root / "audit" / "request_ledger.ndjson"
            ),
            "coordinated_producers": [
                "autonomous_provider_staging_v1", COLLECTOR_VERSION,
            ],
        }
        value.update(changes)
        self.confirmation.write_text(json.dumps(value), encoding="utf-8")

    def test_unknown_total_quota_fails_closed(self):
        self.write_confirmation(account_limit=None)
        guard = SharedQuotaGuard(self.root, self.confirmation, now=NOW)
        with self.assertRaisesRegex(SafetyError, "total_account_quota_unknown"):
            guard.inspect()
        self.assertEqual(
            (self.root / "audit" / "request_ledger.ndjson").read_text(),
            "",
        )

    def test_shared_account_budget_counts_both_collectors(self):
        self.write_confirmation()
        ledger = self.root / "audit" / "request_ledger.ndjson"
        ledger.write_text("".join(
            json.dumps({
                "provider": "bsd_football",
                "attempted_at": f"2026-10-11T{hour:02d}:00:00Z",
                "request_fingerprint": f"request-{hour}",
            }) + "\n"
            for hour in range(8, 12)
        ), encoding="utf-8")
        guard = SharedQuotaGuard(self.root, self.confirmation, now=NOW)
        self.assertEqual(guard.inspect()["remaining_authorized"], 86)

    def test_provider_quota_headers_are_parsed_conservatively(self):
        quota = provider_quota({
            "ratelimit": '"football";r=7499;t=61136',
            "ratelimit-policy": '"football";q=7500;w=86400',
        })
        self.assertTrue(quota["confirmed"])
        self.assertEqual(quota["conservative_remaining_after_request"], 7498)
        self.assertFalse(provider_quota({})["confirmed"])

    def test_quota_confirmation_refresh_requires_current_provider_evidence(self):
        ledger = self.root / "audit" / "request_ledger.ndjson"
        ledger.write_text(json.dumps({
            "provider": "bsd_football",
            "attempted_at": "2026-10-11T11:00:00Z",
            "request_fingerprint": "fixture-observation",
            "http_status": 200,
            "response_headers": {
                "ratelimit": '"football";r=7499;t=46800',
                "ratelimit-policy": '"football";q=7500;w=86400',
            },
        }) + "\n", encoding="utf-8")
        value = refresh_quota_confirmation(
            self.root, self.confirmation, now=NOW,
        )
        self.assertEqual(value["confirmed_remaining"], 7498)
        self.assertEqual(value["protective_reserve"], 100)
        ledger.write_text("", encoding="utf-8")
        with self.assertRaisesRegex(SafetyError, "observation_unavailable"):
            refresh_quota_confirmation(self.root, self.confirmation, now=NOW)

    def test_checkpoint_recovery_from_metadata(self):
        output = self.root / "independent"
        meta = output / "raw" / "events" / "20" / "receipt.json.meta.json"
        meta.parent.mkdir(parents=True)
        meta.write_text(json.dumps({"request_id": "recovered"}), encoding="utf-8")
        self.assertEqual(recovery_completed(output), {"recovered"})

    def test_error_receipt_is_append_only_causal_and_secret_free(self):
        self.write_confirmation()
        output = self.root / "independent"
        task = build_plan(manifest(), set())["http_queue"][0]
        guard = SharedQuotaGuard(self.root, self.confirmation, now=NOW)
        secret = "sensitive-" + "fixture"

        def fake_transport(endpoint, key, timeout):
            return 500, b'{"error":"upstream"}', {
                "content-type": "application/json",
                "authorization": secret,
            }, "HTTP_500"

        record = execute_one(
            task, output=output, api_key=secret, guard=guard,
            now=NOW, transport=fake_transport,
        )
        self.assertEqual(record["semantic_status"], "error")
        self.assertEqual(record["phase"], "postmatch")
        self.assertEqual(
            record["causal_use"],
            "postmatch_truth_only_not_prematch_features",
        )
        self.assertLessEqual(
            datetime.fromisoformat(
                record["source_event_time"].replace("Z", "+00:00")
            ),
            datetime.fromisoformat(
                record["requested_at"].replace("Z", "+00:00")
            ),
        )
        self.assertLessEqual(
            datetime.fromisoformat(
                record["requested_at"].replace("Z", "+00:00")
            ),
            datetime.fromisoformat(
                record["received_at"].replace("Z", "+00:00")
            ),
        )
        self.assertEqual(record["identity_version"], "bsd_global_identity_v3")
        stored = (output / record["raw_path"]).with_suffix(
            ".json.meta.json"
        ).read_text(encoding="utf-8")
        self.assertNotIn(secret, stored)
        self.assertEqual(record["content_sha256"], sha256(b'{"error":"upstream"}'))
        self.assertEqual(
            len((self.root / "audit" / "request_ledger.ndjson")
                .read_text().splitlines()),
            1,
        )


if __name__ == "__main__":
    unittest.main()
