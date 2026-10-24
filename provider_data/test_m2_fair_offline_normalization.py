"""M2: nine fair no-provider-HTTP offline normalization slots."""
import fcntl
import json
import subprocess
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from provider_data.models import Provider, ProviderRawSnapshot

from provider_data.management.commands import run_m2_fair_offline_normalization as m2
from provider_data.product_delivery import M2_SOURCES


class FairNineOfflineTests(SimpleTestCase):
    def paths(self, directory):
        return Path(directory) / "state.json", Path(directory) / "exclusive.lock"

    def test_full_pass_calls_every_provider_once_without_http(self):
        with TemporaryDirectory() as tmp:
            state, lock = self.paths(tmp)
            calls = []

            def fake_call(command, args, *, apply, timeout):
                calls.append((command, {"apply": apply, "timeout": timeout}))
                return command + " HTTP=0"

            with patch.object(m2, "_execute_source", side_effect=fake_call):
                result = m2.run_fair_offline(
                    apply=True, state_file=str(state), lock_file=str(lock),
                )
            self.assertEqual(result["attempted_sources"], 9)
            self.assertEqual(result["failed_sources"], 0)
            self.assertEqual(list(result["providers"]), list(M2_SOURCES))
            self.assertEqual(len(calls), 9)
            self.assertTrue(all(c["apply"] for _, c in calls))
            self.assertEqual(json.loads(state.read_text())["next_source"], 1)
            self.assertEqual(result["next_first_source"], "bsd_football")
            self.assertEqual(result["http_to_providers"], 0)
            self.assertEqual(result["model_promotions"], 0)

    def test_next_run_rotates_start_and_is_not_starved_by_busy_api(self):
        with TemporaryDirectory() as tmp:
            state, lock = self.paths(tmp)
            calls = []
            with patch.object(m2, "_execute_source",
                              side_effect=lambda command, args, *, apply, timeout: calls.append(command) or "OK"):
                first = m2.run_fair_offline(
                    apply=True, state_file=str(state), lock_file=str(lock))
                second = m2.run_fair_offline(
                    apply=True, state_file=str(state), lock_file=str(lock))
            self.assertEqual(first["attempted_sources"], 9)
            self.assertEqual(list(second["providers"])[0], "bsd_football")
            self.assertEqual(json.loads(state.read_text())["next_source"], 2)

    def test_preview_is_read_only_and_preserves_rotation(self):
        with TemporaryDirectory() as tmp:
            state, lock = self.paths(tmp)
            with patch.object(m2, "_execute_source") as run:
                result = m2.run_fair_offline(
                    state_file=str(state), lock_file=str(lock))
            self.assertEqual(result["mode"], "PREVIEW")
            self.assertFalse(state.exists())
            self.assertEqual(run.call_count, 9)
            self.assertTrue(all(
                c.kwargs["apply"] is False for c in run.call_args_list
            ))

    def test_bad_source_does_not_block_other_eight(self):
        with TemporaryDirectory() as tmp:
            state, lock = self.paths(tmp)
            calls = []

            def fake(command, args, *, apply, timeout):
                calls.append(command)
                if args.get("provider") == "jleague_official":
                    raise RuntimeError("Corrupt saved Japanese payload")
                return "OK"

            with patch.object(m2, "_execute_source", side_effect=fake):
                result = m2.run_fair_offline(
                    apply=True, state_file=str(state), lock_file=str(lock))
            self.assertEqual(result["attempted_sources"], 9)
            self.assertEqual(result["failed_sources"], 1)
            self.assertEqual(result["providers"]["jleague_official"]["status"], "FAILED")
            self.assertEqual(result["providers"]["propline"]["status"], "APPLIED")
            self.assertEqual(len(calls), 9)

    def test_deadline_limits_work_and_rotation_prevents_starvation(self):
        with TemporaryDirectory() as tmp:
            state, lock = self.paths(tmp)
            ticks = [0]

            def fake_call(command, args, *, apply, timeout):
                ticks[0] += 200
                return "OK"

            with patch.object(m2, "_execute_source", side_effect=fake_call):
                with patch.object(m2.time, "monotonic", side_effect=lambda: ticks[0]):
                    first = m2.run_fair_offline(
                        apply=True, state_file=str(state), lock_file=str(lock),
                        max_seconds=180)
                    second = m2.run_fair_offline(
                        apply=True, state_file=str(state), lock_file=str(lock),
                        max_seconds=180)
            self.assertEqual(first["attempted_sources"], 1)
            self.assertEqual(first["providers"]["bsd_football"]["status"],
                             "DEFERRED_TIME_BUDGET")
            self.assertEqual(list(second["providers"])[0], "bsd_football")
            self.assertEqual(second["attempted_sources"], 1)

    def test_lock_and_state_corruption_fail_closed(self):
        with TemporaryDirectory() as tmp:
            state, lock = self.paths(tmp)
            with lock.open("w") as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaisesRegex(ValueError, "running"):
                    m2.run_fair_offline(state_file=str(state), lock_file=str(lock))
            state.write_text('{"version":1,"next_source":99}')
            with self.assertRaisesRegex(ValueError, "rotation cursor"):
                m2.run_fair_offline(state_file=str(state), lock_file=str(lock))

    def test_cli_fails_if_provider_lane_failed(self):
        with TemporaryDirectory() as tmp:
            state, lock = self.paths(tmp)
            with patch.object(m2, "_execute_source",
                              side_effect=RuntimeError("Simulated failure")):
                with self.assertRaisesRegex(CommandError, "All attempted M2 provider slots failed"):
                    call_command(
                        "run_m2_fair_offline_normalization",
                        "--state-file", str(state),
                        "--lock-file", str(lock),
                        stdout=StringIO(),
                    )

    def test_failure_reports_sanitized_actionable_root_cause(self):
        completed = type("Done", (), {
            "returncode": 1,
            "stdout": "Traceback (... hidden)\\n"
                      "django.db.utils.OperationalError: canceling statement due to statement timeout",
        })()
        with patch.object(m2.subprocess, "run", return_value=completed):
            with self.assertRaisesRegex(
                RuntimeError, "OperationalError: canceling statement due to statement timeout",
            ):
                m2._execute_source(
                    "backfill_player_career_raw",
                    {"max_receipts": 75, "skip_discovery": True},
                    apply=True, timeout=18,
                )
        self.assertEqual(
            m2._safe_error_line("CommandError: password=super_secret"),
            "REDACTED_DIAGNOSTIC",
        )
        self.assertEqual(
            m2._safe_error_line("RequestException: https://example.com/token/123"),
            "REDACTED_DIAGNOSTIC",
        )

    def test_hung_api_is_cancelled_and_all_other_sources_still_run(self):
        with TemporaryDirectory() as tmp:
            state, lock = self.paths(tmp)
            seen = []

            def source(command, args, *, apply, timeout):
                seen.append(command)
                self.assertLessEqual(timeout, m2.MAX_SOURCE_SECONDS)
                if command == "reindex_fixture_archive_details":
                    raise subprocess.TimeoutExpired(cmd=command, timeout=timeout)
                return "HTTP=0"

            with patch.object(m2, "_execute_source", side_effect=source):
                report = m2.run_fair_offline(
                    apply=True, state_file=str(state), lock_file=str(lock),
                )
            self.assertEqual(report["attempted_sources"], 9)
            self.assertEqual(report["timed_out_sources"], 1)
            self.assertEqual(report["failed_sources"], 0)
            self.assertEqual(len(seen), 9)
            self.assertEqual(
                report["providers"]["api_football"]["status"],
                "DEFERRED_TIMEOUT",
            )
            self.assertEqual(report["providers"]["propline"]["status"],
                             "APPLIED")
            self.assertEqual(json.loads(state.read_text())["next_source"], 1)

    def test_child_process_has_real_deadline_and_database_query_limits(self):
        import sys
        from django.conf import settings
        completed = type("Done", (), {"returncode": 0, "stdout": "HTTP=0"})()
        with patch.object(m2.subprocess, "run", return_value=completed) as execute:
            result = m2._execute_source(
                "normalize_stored_provider_details",
                {"provider": "goal_api", "limit": 50,
                 "no_project": True},
                apply=True, timeout=12.0,
            )
        self.assertEqual(result, "HTTP=0")
        args, kwargs = execute.call_args
        self.assertEqual(args[0][:4], [
            sys.executable, "-B", "manage.py",
            "normalize_stored_provider_details",
        ])
        self.assertIn("--provider", args[0])
        self.assertIn("--no-project", args[0])
        self.assertIn("--apply", args[0])
        self.assertEqual(kwargs["timeout"], 12.0)
        self.assertEqual(kwargs["cwd"], str(settings.BASE_DIR))
        self.assertIn("statement_timeout=14000", kwargs["env"]["PGOPTIONS"])
        self.assertIn("lock_timeout=3000", kwargs["env"]["PGOPTIONS"])

    def test_cli_all_source_timeouts_fail_unit_without_starvation(self):
        with TemporaryDirectory() as tmp:
            state, lock = self.paths(tmp)
            def always_timeout(command, args, *, apply, timeout):
                raise subprocess.TimeoutExpired(command, timeout)

            with patch.object(m2, "_execute_source", side_effect=always_timeout):
                with self.assertRaisesRegex(CommandError, "All attempted"):
                    call_command(
                        "run_m2_fair_offline_normalization",
                        "--state-file", str(state),
                        "--lock-file", str(lock),
                        stdout=StringIO(),
                    )

    def test_whitelist_has_all_nine_without_unrestricted_collectors(self):
        self.assertEqual(set(m2.OFFLINE_TASKS), set(M2_SOURCES))
        self.assertEqual(len(m2.OFFLINE_TASKS), 9)
        for name, args in m2.OFFLINE_TASKS.values():
            self.assertFalse(name.startswith("collect_"))
            self.assertFalse(name.startswith("sync_"))
            self.assertNotIn("force", args)
            self.assertNotIn("auto_promote", args)
        self.assertEqual(
            m2.OFFLINE_TASKS["the_odds_api"][1]["provider"], "the_odds_api")
        self.assertEqual(
            m2.OFFLINE_TASKS["propline"][1]["provider"], "propline")


class SourceScopedOfflineCommandTests(SimpleTestCase):
    def test_goal_and_jleague_each_get_only_their_own_queue(self):
        path = "provider_data.management.commands.normalize_stored_provider_details"
        for provider in ("goal_api", "jleague_official"):
            output = StringIO()
            with patch(path + ".candidates", return_value=[]) as candidates:
                call_command(
                    "normalize_stored_provider_details",
                    "--provider", provider, "--limit", "40",
                    "--no-project", stdout=output,
                )
            candidates.assert_called_once_with(provider, 40)
            self.assertIn("HTTP=0", output.getvalue())

    def test_existing_default_mixed_mode_still_splits_slots(self):
        path = "provider_data.management.commands.normalize_stored_provider_details"
        with patch(path + ".candidates", return_value=[]) as candidates:
            call_command("normalize_stored_provider_details", "--limit", "40",
                         "--no-project", stdout=StringIO())
        args = [c.args for c in candidates.call_args_list]
        self.assertEqual(args[:2],
                         [("goal_api", 20), ("jleague_official", 20)])
        # Old mixed mode retains its spare-capacity refill behavior.
        self.assertEqual(args[2:],
                         [("goal_api", 40), ("jleague_official", 40)])

    def test_beton_detached_worktree_uses_shared_source_and_lock(self):
        from provider_data.management.commands.run_m2_fair_offline_normalization import (
            OFFLINE_TASKS, SOURCE_ROOT,
        )
        opts = OFFLINE_TASKS["beton_altenar"][1]
        self.assertEqual(
            opts["history_root"],
            str(SOURCE_ROOT / "cache/beton_altenar/history"),
        )
        self.assertEqual(
            opts["lock_file"], str(SOURCE_ROOT / "logs/beton_normalize.lock"),
        )
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            source = folder / "history"
            source.mkdir()
            output = StringIO()
            call_command(
                "normalize_beton_altenar_history",
                "--history-root", str(source),
                "--normalized-root", str(folder / "out"),
                "--lock-file", str(folder / "lock"),
                stdout=output,
            )
            self.assertIn("ALL_ARCHIVES_ALREADY_NORMALIZED", output.getvalue())
            self.assertFalse((folder / "lock").exists())

    def test_odds_provider_selector_rejects_other_sources(self):
        from provider_data.management.commands.materialize_free_soccer_odds import (
            run_once,
        )
        with self.assertRaisesRegex(ValueError, "Unsupported source-specific"):
            run_once(provider_slug="api_football")


class TwoIndependentFreeOddsOfflineTests(TestCase):
    def test_one_source_does_not_consume_other_source_raw(self):
        from provider_data.management.commands.materialize_free_soccer_odds import (
            run_once,
        )
        for slug in ("the_odds_api", "propline"):
            provider = Provider.objects.create(
                slug=slug, name=slug, is_enabled=True,
            )
            ProviderRawSnapshot.objects.create(
                provider=provider, capability="odds",
                external_match_id="", semantic_status="success",
                fetched_at=timezone.now(), payload={"data": []},
            )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("M2 must not call provider HTTP")):
            for slug in ("the_odds_api", "propline"):
                single = run_once(
                    apply=False, limit=50, provider_slug=slug,
                )
                self.assertEqual(single["snapshots"], 1)
                self.assertEqual(single["http"], 0)
                self.assertEqual(single["model_promotions"], 0)
            mixed = run_once(apply=False, limit=50)
            self.assertEqual(mixed["snapshots"], 2)
