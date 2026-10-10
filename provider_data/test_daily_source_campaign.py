from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest import TestCase

from scripts.provider_research.daily_source_campaign import Collector, load_env


class DailySourceCampaignTests(TestCase):
    def test_load_env_does_not_evaluate_shell_metacharacters(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("KEY=)a#b$c(\nQUOTED='literal value'\n", encoding="utf-8")
            self.assertEqual(load_env(path), {"KEY": ")a#b$c(", "QUOTED": "literal value"})

    def test_checkpoint_deduplicates_request_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            collector = Collector(
                provider="highlightly",
                api_key="not-a-real-key",
                output=Path(directory),
                hard_limit=100,
                timeout=1,
                sleep_seconds=0,
            )
            request_key = json.dumps(["/leagues", [["limit", 1]]], separators=(",", ":"))
            import hashlib

            request_hash = hashlib.sha256(request_key.encode()).hexdigest()
            raw_path = Path(directory) / "cached.json"
            raw_path.write_text('{"data": []}', encoding="utf-8")
            collector.completed.add(request_hash)
            collector.cached[request_hash] = {
                "http_status": 200,
                "raw_path": str(raw_path),
            }
            self.assertEqual(
                collector.get("/leagues", params={"limit": 1}, capability="quota_probe"),
                (200, {"data": []}),
            )

    def test_hard_limits_are_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            collector = Collector(
                provider="goal_api",
                api_key="not-a-real-key",
                output=Path(directory),
                hard_limit=1,
                timeout=1,
                sleep_seconds=0,
            )
            collector.requests_used = 1
            self.assertFalse(collector._can_request())
            self.assertEqual(collector.halted_reason, "hard_limit_reached")

    def test_raw_byte_limit_is_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            collector = Collector(
                provider="goal_api",
                api_key="not-a-real-key",
                output=Path(directory),
                hard_limit=5,
                timeout=1,
                sleep_seconds=0,
                max_raw_bytes=1024,
            )
            collector.raw_bytes_used = 1024
            self.assertFalse(collector._can_request())
            self.assertEqual(collector.halted_reason, "raw_byte_limit_reached")
