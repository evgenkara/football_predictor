"""M2: recover saved player/roster facts without spending provider quotas."""
import gzip
import hashlib
import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
    ProviderArchiveTask,
)
from provider_data.management.commands import (
    run_m2_fair_offline_normalization as fair,
)
from provider_data.models import Provider
from provider_data.product_delivery import M2_SOURCES


class M2SavedPlayerFactTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = Provider.objects.create(
            slug="api_football", name="API-Football",
        )

    def receipt(self, endpoint, params, response, *, malformed=False):
        identity = hashlib.sha256(
            (endpoint + json.dumps(params, sort_keys=True)
             + str(ProviderArchiveTask.objects.count())).encode()
        ).hexdigest()
        task = ProviderArchiveTask.objects.create(
            provider=self.provider, endpoint=endpoint,
            request_hash=identity, params=params,
        )
        payload = {"parameters": params, "response": response}
        body = json.dumps(payload).encode()
        return ProviderArchiveReceipt.objects.create(
            provider=self.provider, task=task, endpoint=endpoint,
            params=params, observed_at=timezone.now(),
            http_status=200, payload_json_valid=True,
            raw_sha256=hashlib.sha256(body).hexdigest(),
            raw_body_size=len(body),
            raw_body_gzip=(
                b"broken gzip" if malformed else gzip.compress(body)
            ),
        )

    def test_offline_player_career_checkpoint_and_no_paid_task_discovery(self):
        # A stored season discovery must not request paid archive backfill.
        self.receipt("/players/seasons", {"player": 901}, [2025, 2026])
        teams = self.receipt("/players/teams", {"player": 901}, [
            {"team": {"id": 20, "name": "Old Club"}, "seasons": [2024]},
        ])
        player = self.receipt("/players", {"id": 901, "season": 2026}, [{
            "player": {"id": 901, "name": "Saved Player"},
            "statistics": [{"league": {"id": 33, "season": 2026},
                            "team": {"id": 44}, "games": {"minutes": 810}}],
        }])
        injury = self.receipt("/injuries", {"player": 901}, [{
            "player": {"id": 901}, "fixture": {"id": 1200},
            "reason": "Injury",
        }])
        transfer = self.receipt("/transfers", {"player": 901}, [{
            "player": {"id": 901}, "transfers": [
                {"date": "2025-06-01",
                 "teams": {"in": {"id": 44}, "out": {"id": 20}}},
            ],
        }])
        with TemporaryDirectory() as folder:
            cursor = Path(folder) / "player.json"
            before_tasks = ProviderArchiveTask.objects.count()
            # This call must never be reached in offline M2. Legacy
            # manual commands retain their original discovery behavior.
            with patch("provider_data.management.commands.backfill_player_career_raw.expand",
                       side_effect=AssertionError("paid queue forbidden")):
                for expected_count, expected_last in (
                    (2, player.pk), (2, transfer.pk), (0, transfer.pk),
                ):
                    output = StringIO()
                    call_command(
                        "backfill_player_career_raw", "--apply",
                        "--skip-discovery", "--max-receipts", "2",
                        "--checkpoint-file", str(cursor), stdout=output,
                    )
                    self.assertIn(
                        f"processed={expected_count}", output.getvalue(),
                    )
                    self.assertEqual(
                        json.loads(cursor.read_text())["after_id"], expected_last,
                    )
            self.assertEqual(
                ProviderArchiveTask.objects.count(), before_tasks,
            )
            self.assertEqual(
                ProviderArchiveEntityObservation.objects.filter(
                    receipt=teams, entity_type="player_team_history",
                ).count(), 1,
            )
            self.assertEqual(
                ProviderArchiveEntityObservation.objects.filter(
                    receipt=player, entity_type="player",
                ).count(), 1,
            )
            self.assertEqual(
                ProviderArchiveEntityObservation.objects.filter(
                    receipt=injury, entity_type="injury",
                ).count(), 1,
            )
            self.assertEqual(
                ProviderArchiveEntityObservation.objects.filter(
                    receipt=transfer, entity_type="transfer_history",
                ).count(), 1,
            )

    def test_newest_first_creates_current_player_facts_without_new_api_tasks(self):
        oldest = self.receipt("/players", {"id": 101}, [])
        middle = self.receipt("/players", {"id": 102}, [{
            "player": {"id": 102, "name": "Middle Athlete"},
        }])
        newest = self.receipt("/players", {"id": 103}, [{
            "player": {"id": 103, "name": "Recent Athlete"},
            "statistics": [{"games": {"minutes": 900}}],
        }])
        with TemporaryDirectory() as folder:
            cursor = Path(folder) / "player_recent.json"
            original_tasks = ProviderArchiveTask.objects.count()
            with patch("provider_data.management.commands.backfill_player_career_raw.expand",
                       side_effect=AssertionError("No paid archive tasks")):
                for expected_id, expected_kind in (
                    (newest.pk, "player"),
                    (middle.pk, "player"),
                    (oldest.pk, None),
                ):
                    output = StringIO()
                    call_command(
                        "backfill_player_career_raw", "--apply",
                        "--skip-discovery", "--newest-first",
                        "--max-receipts", "1", "--checkpoint-file",
                        str(cursor), stdout=output,
                    )
                    self.assertEqual(
                        json.loads(cursor.read_text())["before_id"],
                        expected_id,
                    )
                    self.assertIn("scan=newest", output.getvalue())
                    self.assertIn("new_season_tasks=0", output.getvalue())
                    if expected_kind is not None:
                        self.assertTrue(
                            ProviderArchiveEntityObservation.objects.filter(
                                receipt_id=expected_id,
                                entity_type=expected_kind,
                            ).exists()
                        )
                self.assertEqual(
                    ProviderArchiveTask.objects.count(), original_tasks,
                )
                # Exhausted descending history resets its own cursor but
                # never overwrites the legacy ascending player cursor.
                call_command(
                    "backfill_player_career_raw", "--apply",
                    "--skip-discovery", "--newest-first",
                    "--max-receipts", "1",
                    "--checkpoint-file", str(cursor),
                    stdout=StringIO(),
                )
                self.assertEqual(
                    json.loads(cursor.read_text())["before_id"], 0,
                )
        self.assertFalse(
            ProviderArchiveEntityObservation.objects.filter(
                receipt=oldest,
            ).exists()
        )

    def test_newest_checkpoint_invalid_and_legacy_fails_closed(self):
        self.receipt("/players", {"id": 5}, [{
            "player": {"id": 5, "name": "Verified"},
        }])
        with TemporaryDirectory() as folder:
            cursor = Path(folder) / "recent.json"
            with self.assertRaisesRegex(CommandError, "requires"):
                call_command(
                    "backfill_player_career_raw", "--apply",
                    "--newest-first", "--checkpoint-file", str(cursor),
                    stdout=StringIO(),
                )
            cursor.write_text('{"version":1,"before_id":-2}')
            with self.assertRaisesRegex(CommandError, "Invalid recent"):
                call_command(
                    "backfill_player_career_raw", "--apply",
                    "--newest-first", "--skip-discovery",
                    "--checkpoint-file", str(cursor),
                    stdout=StringIO(),
                )
            self.assertFalse(ProviderArchiveEntityObservation.objects.exists())

    def test_unreadable_receipt_leaves_checkpoint_unchanged(self):
        self.receipt("/players", {"id": 11}, [{
            "player": {"id": 11, "name": "Stored"},
        }])
        bad = self.receipt(
            "/players", {"id": 12}, [{"player": {"id": 12}}],
            malformed=True,
        )
        with TemporaryDirectory() as folder:
            cursor = Path(folder) / "player.json"
            with self.assertRaisesRegex(CommandError, "Unreadable saved RAW"):
                call_command(
                    "backfill_player_career_raw", "--apply",
                    "--skip-discovery", "--max-receipts", "2",
                    "--checkpoint-file", str(cursor),
                    stdout=StringIO(),
                )
            self.assertFalse(cursor.exists())
            self.assertEqual(
                ProviderArchiveEntityObservation.objects.filter(
                    receipt=bad,
                ).count(), 0,
            )

    def test_preview_and_invalid_checkpoint_never_write(self):
        self.receipt("/players", {"id": 11}, [{
            "player": {"id": 11, "name": "Saved Player"},
        }])
        with TemporaryDirectory() as folder:
            cursor = Path(folder) / "player.json"
            call_command(
                "backfill_player_career_raw",
                "--skip-discovery", "--max-receipts", "1",
                "--checkpoint-file", str(cursor),
                stdout=StringIO(),
            )
            self.assertFalse(cursor.exists())
            self.assertFalse(ProviderArchiveEntityObservation.objects.exists())
            cursor.write_text('{"version":1,"after_id":-1}')
            with self.assertRaisesRegex(CommandError, "Invalid archive checkpoint"):
                call_command(
                    "backfill_player_career_raw", "--apply",
                    "--skip-discovery",
                    "--checkpoint-file", str(cursor),
                    stdout=StringIO(),
                )


class M2FairFactRotationTests(SimpleTestCase):
    def test_one_slot_each_source_and_alternate_player_and_roster(self):
        with TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            lock = Path(folder) / "runner.lock"
            first, second = [], []

            def current_call(command, args, *, apply, timeout):
                current.append((command, args))
                return "HTTP=0"

            with patch.object(fair, "_execute_source",
                              side_effect=current_call):
                current = first
                one = fair.run_fair_offline(
                    apply=True, state_file=str(state),
                    lock_file=str(lock),
                )
                current = second
                two = fair.run_fair_offline(
                    apply=True, state_file=str(state),
                    lock_file=str(lock),
                )
            self.assertEqual(len(first), 9)
            self.assertEqual(len(second), 9)
            self.assertEqual(one["attempted_sources"], 9)
            self.assertEqual(two["attempted_sources"], 9)
            self.assertEqual(one["failed_sources"], 0)
            self.assertEqual(two["failed_sources"], 0)
            self.assertEqual(one["timed_out_sources"], 0)
            self.assertEqual(two["timed_out_sources"], 0)
            self.assertEqual(first[0][0], "reindex_fixture_archive_details")
            self.assertEqual(first[1][0], "normalize_bsd_football_details")
            self.assertEqual(
                dict(second)["backfill_player_career_raw"]["skip_discovery"],
                True,
            )
            self.assertIn("project_bsd_stored_rosters", dict(second))
            self.assertEqual(
                dict(first)["project_pfl_postmatch_protocols"],
                {"limit": 50},
            )
            self.assertEqual(
                dict(second)["collect_pfl_team_rosters"],
                {"repair_only": True},
            )
            self.assertEqual(
                json.loads(state.read_text())["source_turns"], 2,
            )
            self.assertEqual(len(set(M2_SOURCES)), 9)

    def test_four_passes_balance_new_and_historical_player_replay(self):
        with TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            lock = Path(folder) / "lock"
            groups = []

            def sample(command, args, *, apply, timeout):
                current.append((command, args))
                return "OK"

            with patch.object(fair, "_execute_source", side_effect=sample):
                for _ in range(4):
                    current = []
                    fair.run_fair_offline(
                        apply=True, state_file=str(state),
                        lock_file=str(lock),
                    )
                    groups.append(current)
            self.assertTrue(all(len(g) == 9 for g in groups))
            self.assertEqual(
                [next((args.get("newest_first", False)
                       for command, args in group
                       if command == "backfill_player_career_raw"), None)
                 for group in groups],
                [None, True, None, False],
            )
            self.assertEqual(
                json.loads(state.read_text())["source_turns"], 4,
            )

    def test_pfl_alt_slot_is_offline_and_does_not_steal_other_providers(self):
        with TemporaryDirectory() as folder:
            state = Path(folder) / "rotation.json"
            lock = Path(folder) / "rotation.lock"
            state.write_text(json.dumps({
                "version": 1, "next_source": 0, "source_turns": 1,
            }))
            invoked = []

            def fake_run(command, args, *, apply, timeout):
                invoked.append((command, args, apply, timeout))
                return "HTTP=0"

            with patch.object(fair, "_execute_source", side_effect=fake_run):
                result = fair.run_fair_offline(
                    apply=True, state_file=str(state),
                    lock_file=str(lock),
                )

            self.assertEqual(result["attempted_sources"], 9)
            self.assertEqual(result["failed_sources"], 0)
            self.assertEqual(result["timed_out_sources"], 0)
            self.assertEqual(len(invoked), 9)
            self.assertEqual(
                sum(command == "collect_pfl_team_rosters"
                    for command, *_ in invoked), 1,
            )
            pfl_command, pfl_args, pfl_apply, pfl_slot = next(
                invocation for invocation in invoked
                if invocation[0] == "collect_pfl_team_rosters"
            )
            self.assertEqual(pfl_args, {"repair_only": True})
            self.assertTrue(pfl_apply)
            self.assertLessEqual(pfl_slot, fair.MAX_SOURCE_SECONDS)
            self.assertNotIn("project_pfl_postmatch_protocols", [
                cmd for cmd, *_ in invoked
            ])
            self.assertNotIn("project_pfl_official_logos", [
                cmd for cmd, *_ in invoked
            ])
            self.assertEqual(
                set(result["providers"]),
                set(M2_SOURCES),
            )

    def test_legacy_state_rotates_without_migration_or_extra_work(self):
        with TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            lock = Path(folder) / "runner.lock"
            state.write_text('{"version":1,"next_source":4}')
            commands = []
            with patch.object(
                fair, "_execute_source",
                side_effect=lambda command, args, *, apply, timeout:
                    commands.append(command) or "OK",
            ):
                fair.run_fair_offline(
                    apply=True, state_file=str(state),
                    lock_file=str(lock),
                )
            self.assertEqual(len(commands), 9)
            self.assertEqual(
                json.loads(state.read_text()),
                {"version": 1, "next_source": 5, "source_turns": 1},
            )
