"""Single-run, resumable multi-page BSD M1 worker; no provider HTTP."""
import fcntl
import json
import os
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase

from provider_data.management.commands import run_bsd_offline_backlog as job


class BSDOfflineBacklogWorkerTests(SimpleTestCase):
    def test_resume_across_many_pages_with_independent_cursors(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            seen = []

            def identity(*, apply, limit, after_link_id, days):
                seen.append(("identity", after_link_id, apply))
                if after_link_id == 0:
                    return {"scanned": 2, "next_after_link_id": 11,
                            "ready": 2, "verified_links": 2 if apply else 0,
                            "http": 0, "model_promotions": 0}
                return {"scanned": 1, "next_after_link_id": 15,
                        "verified_links": 1 if apply else 0,
                        "http": 0, "model_promotions": 0}

            def archive(*, apply, limit, after_link_id):
                seen.append(("archive", after_link_id, apply))
                if after_link_id == 0:
                    return {"verified_links_scanned": 2, "next_after_link_id": 7,
                            "lineups.saved": 2 if apply else 0, "http": 0}
                return {"verified_links_scanned": 0, "http": 0}

            stages = (
                ("identity", "identity_after_link_id", "scanned", identity),
                ("archive", "archive_after_link_id",
                 "verified_links_scanned", archive),
            )
            with patch.object(job, "STAGES", stages):
                first = job.drain_bsd_backlog(
                    apply=True, state_file=path, batch_size=2,
                    batches_per_phase=1, max_seconds=30,
                )
                self.assertEqual(first["identity"]["verified_links"], 2)
                self.assertEqual(json.loads(path.read_text())[
                    "identity_after_link_id"], 11)
                self.assertEqual(json.loads(path.read_text())[
                    "archive_after_link_id"], 7)
                second = job.drain_bsd_backlog(
                    apply=True, state_file=path, batch_size=2,
                    batches_per_phase=2, max_seconds=30,
                )
                self.assertTrue(second["identity"]["queue_pass_completed"])
                self.assertTrue(second["archive"]["queue_pass_completed"])
                saved = json.loads(path.read_text())
                self.assertEqual(saved["identity_after_link_id"], 0)
                self.assertEqual(saved["archive_after_link_id"], 0)
                self.assertIn(("identity", 11, True), seen)
                self.assertIn(("archive", 7, True), seen)

    def test_preview_never_writes_checkpoint_or_provider(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "preview.json"
            calls = []

            def source(*, apply, limit, after_link_id, **kwargs):
                calls.append((apply, after_link_id))
                return {"scanned": 0, "verified_links_scanned": 0, "http": 0}

            stages = (
                ("identity", "identity_after_link_id", "scanned", source),
                ("archive", "archive_after_link_id",
                 "verified_links_scanned", source),
            )
            with patch.object(job, "STAGES", stages):
                report = job.drain_bsd_backlog(
                    state_file=path, max_seconds=30
                )
            self.assertEqual(report["mode"], "PREVIEW")
            self.assertEqual(calls, [(False, 0), (False, 0)])
            self.assertFalse(path.exists())

    def test_bad_cursor_does_not_advance_checkpoint(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "bad.json"

            def broken(*, apply, limit, after_link_id, **kwargs):
                return {"scanned": 2, "next_after_link_id": after_link_id,
                        "http": 0}

            def never(*args, **kwargs):
                raise AssertionError("Archive phase executed after failure")

            stages = (
                ("identity", "identity_after_link_id", "scanned", broken),
                ("archive", "archive_after_link_id",
                 "verified_links_scanned", never),
            )
            with patch.object(job, "STAGES", stages):
                with self.assertRaisesRegex(RuntimeError, "did not advance"):
                    job.drain_bsd_backlog(
                        apply=True, state_file=path, batch_size=2,
                        max_seconds=30,
                    )
            self.assertFalse(path.exists())

    def test_failure_resumes_from_last_durable_success(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "resume.json"
            observed = []

            def sometimes(*, apply, limit, after_link_id, **kwargs):
                observed.append(after_link_id)
                if after_link_id == 0:
                    return {"scanned": 2, "next_after_link_id": 10, "http": 0}
                if len(observed) == 2:
                    raise RuntimeError("Simulated interruption")
                return {"scanned": 0, "http": 0}

            def empty(*, apply, limit, after_link_id, **kwargs):
                return {"verified_links_scanned": 0, "http": 0}

            stages = (
                ("identity", "identity_after_link_id", "scanned", sometimes),
                ("archive", "archive_after_link_id",
                 "verified_links_scanned", empty),
            )
            with patch.object(job, "STAGES", stages):
                with self.assertRaisesRegex(RuntimeError, "interruption"):
                    job.drain_bsd_backlog(
                        apply=True, state_file=path, batch_size=2,
                        batches_per_phase=2, max_seconds=30,
                    )
                self.assertEqual(json.loads(path.read_text())[
                    "identity_after_link_id"], 10)
                job.drain_bsd_backlog(
                    apply=True, state_file=path, batch_size=2,
                    batches_per_phase=2, max_seconds=30,
                )
            self.assertEqual(observed, [0, 10, 10])
            self.assertEqual(json.loads(path.read_text())[
                "identity_after_link_id"], 0)

    def test_nonblocking_lock_prevents_parallel_workers(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "parallel.json"
            lock = path.with_name(path.name + ".lock")
            with open(lock, "w") as fd:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaisesRegex(ValueError, "owns the lock"):
                    job.drain_bsd_backlog(state_file=path)
            self.assertFalse(path.exists())

    def test_invalid_state_and_bounds_fail_closed(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "invalid.json"
            path.write_text('{"version":1,"identity_after_link_id":-1}')
            with self.assertRaisesRegex(ValueError, "Invalid saved cursor"):
                job.drain_bsd_backlog(state_file=path)
            path.unlink()
            for kwargs in (
                {"batch_size": 501}, {"batches_per_phase": 0},
                {"max_seconds": 1}, {"days": 400},
            ):
                with self.assertRaises(ValueError):
                    job.drain_bsd_backlog(state_file=path, **kwargs)

    def test_management_command_reports_offline_and_has_no_implicit_apply(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "cli.json"

            def none(*, apply, limit, after_link_id, **kwargs):
                assert not apply
                return {"scanned": 0, "verified_links_scanned": 0, "http": 0}

            stages = (
                ("identity", "identity_after_link_id", "scanned", none),
                ("archive", "archive_after_link_id",
                 "verified_links_scanned", none),
            )
            output = StringIO()
            with patch.object(job, "STAGES", stages):
                call_command("run_bsd_offline_backlog",
                             "--state-file", str(path), stdout=output)
            self.assertIn('"mode": "PREVIEW"', output.getvalue())
            self.assertFalse(path.exists())
