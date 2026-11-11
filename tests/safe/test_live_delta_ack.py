"""Offline LIVE Delta sender ACK gate: never contact football providers or VPS."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class LiveDeltaSenderAckTests(unittest.TestCase):
    def run_sender(self, remote="good", empty=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / "project"
            mockbin = root / "mockbin"
            for path in (project / "scripts", project / "logs",
                         project / ".venv/bin", mockbin):
                path.mkdir(parents=True)
            original = (ROOT / "scripts/magicscore_live_delta_push.sh").read_text()
            source = original.replace(
                "PROJECT=/data/projects/football_predictor",
                f"PROJECT={project}", 1,
            )
            self.assertNotEqual(original, source)
            script = root / "sender.sh"
            script.write_text(source)
            (project / "scripts/control_delivery_ack.sh").write_text(
                (ROOT / "scripts/control_delivery_ack.sh").read_text()
            )
            fake_python = project / ".venv/bin/python"
            fake_python.write_text(
                '#!/usr/bin/env bash\n'
                'set -Eeuo pipefail\n'
                'if [[ "$1" == manage.py ]]; then\n'
                '  shift\n'
                '  output=""\n'
                '  while (($#)); do\n'
                '    if [[ "$1" == --output ]]; then output="$2"; break; fi\n'
                '    shift\n'
                '  done\n'
                '  python3 - "$output" <<\'PYMOCK\'\n'
                'import gzip, json, os, sys\n'
                'rows = [] if os.environ.get("MOCK_EMPTY") == "1" else [{"id": 1}]\n'
                'payload = {"kind": "live_delta_v1", "sections": {\n'
                '    "football.Match": {"rows": rows},\n'
                '    "football.TournamentStandings": {"rows": []},\n'
                '}}\n'
                'with gzip.open(sys.argv[1], "wt") as stream:\n'
                '    json.dump(payload, stream)\n'
                'PYMOCK\n'
                'else\n'
                '  exec python3 "$@"\n'
                'fi\n'
            )
            fake_python.chmod(0o755)
            rsync = mockbin / "rsync"
            rsync.write_text("#!/bin/bash\nexit 0\n")
            rsync.chmod(0o755)
            ssh = mockbin / "ssh"
            ssh.write_text(
                '#!/usr/bin/env bash\n'
                'echo invoked >> "$MOCK_SSH_TRACE"\n'
                'if [[ "$MOCK_REMOTE" == good ]]; then\n'
                '  echo "CONTROL_REMOTE_LOG started=100 mtime=101 before='
                + "0" * 64 + " after=" + "1" * 64 + '"\n'
                '  echo "PRODUCT_SYNC_ACK schema=5 kind=live_delta_v1 result=success"\n'
                'elif [[ "$MOCK_REMOTE" == stale ]]; then\n'
                '  echo "CONTROL_REMOTE_LOG started=100 mtime=99 before='
                + "0" * 64 + " after=" + "1" * 64 + '"\n'
                '  echo "PRODUCT_SYNC_ACK schema=5 kind=live_delta_v1 result=success"\n'
                'else\n'
                '  echo "PRODUCT_SYNC_ACK schema=5 kind=product_snapshot_v1 result=success"\n'
                'fi\n'
            )
            ssh.chmod(0o755)
            trace = root / "calls"
            proc = subprocess.run(
                ["bash", str(script)],
                env={**os.environ,
                     "PATH": str(mockbin) + ":" + os.environ["PATH"],
                     "MOCK_REMOTE": remote, "MOCK_EMPTY": "1" if empty else "0",
                     "MOCK_SSH_TRACE": str(trace)},
                capture_output=True, text=True, timeout=12,
            )
            receipt_path = (
                project / "artifacts/provider_product_delivery/live_delta_v1.receipt.json"
            )
            receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else None
            checkpoint = (project / "logs/magicscore_live_delta_checkpoint.txt").exists()
            calls = trace.read_text().splitlines() if trace.exists() else []
            return proc, receipt, checkpoint, calls

    def test_genuine_ack_updates_receipt_and_checkpoint(self):
        proc, receipt, checkpoint, calls = self.run_sender()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(checkpoint)
        self.assertEqual(len(calls), 1)
        self.assertEqual(receipt["name"], "live_delta")
        self.assertEqual(receipt["schema"], 5)
        self.assertEqual(receipt["kind"], "live_delta_v1")
        self.assertEqual(receipt["objects"], 1)
        self.assertRegex(receipt["source_sha"], r"^[0-9a-f]{64}$")

    def test_wrong_ack_never_advances_checkpoint(self):
        proc, receipt, checkpoint, calls = self.run_sender(remote="wrong")
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(receipt)
        self.assertFalse(checkpoint)

    def test_stale_log_cannot_prove_new_import(self):
        proc, receipt, checkpoint, calls = self.run_sender(remote="stale")
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(receipt)
        self.assertFalse(checkpoint)

    def test_no_changes_is_not_fabricated_import_ack(self):
        proc, receipt, checkpoint, calls = self.run_sender(empty=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(checkpoint)
        self.assertIsNone(receipt)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
