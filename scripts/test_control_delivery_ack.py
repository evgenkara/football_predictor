"""Offline regression tests for fail-closed Product Sync ACK parsing."""
from pathlib import Path
import subprocess
import tempfile
import unittest


HELPER = Path(__file__).with_name("control_delivery_ack.sh")


class DeliveryAckTests(unittest.TestCase):
    before = "a" * 64
    after = "b" * 64

    def marker(self, started=100, mtime=100, *, changed=True):
        after = self.after if changed else self.before
        return f"CONTROL_REMOTE_LOG started={started} mtime={mtime} before={self.before} after={after}"

    def verify(self, log, expected):
        command = (
            'source "$1"; magicscore_verify_remote_ack "$2" "$3"'
        )
        return subprocess.run(
            ["bash", "-c", command, "ack-test", str(HELPER), log, expected],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=5,
        ).returncode == 0

    def test_current_schema5_ack_is_accepted(self):
        expected = "PRODUCT_SYNC_ACK schema=5 kind=product_snapshot_v1 result=success"
        log = f"{self.marker()}\n{expected}\n"
        self.assertTrue(self.verify(log, expected))

    def test_stale_remote_log_is_rejected(self):
        expected = "PRODUCT_SYNC_ACK schema=5 kind=product_snapshot_v1 result=success"
        log = f"{self.marker(101, 100)}\n{expected}\n"
        self.assertFalse(self.verify(log, expected))

    def test_schema_or_kind_mismatch_is_rejected(self):
        expected = "PRODUCT_SYNC_ACK schema=5 kind=product_snapshot_v1 result=success"
        for ack in (
            "PRODUCT_SYNC_ACK schema=6 kind=product_snapshot_v1 result=success",
            "PRODUCT_SYNC_ACK schema=5 kind=live_delta_v1 result=success",
        ):
            with self.subTest(ack=ack):
                self.assertFalse(self.verify(
                    f"{self.marker(100, 101)}\n{ack}\n", expected
                ))

    def test_duplicate_or_missing_freshness_marker_is_rejected(self):
        expected = "PRODUCT_SYNC_ACK schema=5 kind=product_snapshot_v1 result=success"
        self.assertFalse(self.verify(expected, expected))
        marker = self.marker(100, 101)
        self.assertFalse(self.verify(f"{marker}\n{marker}\n{expected}", expected))

    def test_unchanged_log_metadata_is_rejected(self):
        expected = "PRODUCT_SYNC_ACK schema=5 kind=product_snapshot_v1 result=success"
        self.assertFalse(self.verify(f"{self.marker(changed=False)}\n{expected}", expected))

    def test_failed_remote_never_reaches_receipt_or_cursor_commit(self):
        expected = "PRODUCT_SYNC_ACK schema=6 kind=provider_archive_delta_v1 result=success"
        bad_log = f"{self.marker(changed=False)}\n{expected}\n"
        with tempfile.TemporaryDirectory() as folder:
            receipt = Path(folder) / "receipt.json"
            cursor = Path(folder) / "cursor"
            cursor.write_text("7\n")
            command = (
                'source "$1"; magicscore_verify_remote_ack "$2" "$3" '
                '&& printf receipt >"$4" && printf 8 >"$5"'
            )
            result = subprocess.run(
                ["bash", "-c", command, "ack-test", str(HELPER), bad_log,
                 expected, str(receipt), str(cursor)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=5,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(receipt.exists())
            self.assertEqual(cursor.read_text(), "7\n")


if __name__ == "__main__":
    unittest.main()
