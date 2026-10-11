import importlib.util
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).parent
spec = importlib.util.spec_from_file_location("p26b", HERE / "lfa_p26b_reconcile.py")
p26b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p26b)

BASE = (
    'from provider_data.models import ProviderCapabilityCode\n'
    'from provider_data.normalizers import api_football, bsd_football\n'
    '\nNORMALIZERS = {\n}\n'
)
SRC = (HERE / "lfa_p26_normalizer.py").read_bytes()

class ReconcileTests(unittest.TestCase):
    def test_unregistered_same(self):
        choice, patched = p26b.decide(SRC, SRC, BASE)
        self.assertEqual(choice, 'REGISTER_ONLY')
        self.assertIn(p26b.ENTRY, patched)
        compile(patched, '<reg>', 'exec')

    def test_already_registered_idempotent(self):
        _, patched = p26b.decide(SRC, SRC, BASE)
        choice, newer = p26b.decide(SRC, SRC, patched)
        self.assertEqual(choice, 'ALREADY_INSTALLED')
        self.assertIsNone(newer)

    def test_mismatched_existing_refused(self):
        with self.assertRaises(SystemExit) as e:
            p26b.decide(SRC, SRC + b'\n# different', BASE)
        self.assertIn('DIFFERS', str(e.exception))

    def test_partial_import_refused(self):
        with self.assertRaises(SystemExit):
            p26b.decide(SRC, SRC, BASE.replace(p26b.IMPORT_OLD, p26b.IMPORT_NEW))

    def test_partial_entry_refused(self):
        with self.assertRaises(SystemExit):
            p26b.decide(SRC, SRC, BASE.replace(p26b.ANCHOR, p26b.ANCHOR + p26b.ENTRY))

    def test_changed_anchor_refused(self):
        with self.assertRaises(SystemExit):
            p26b.decide(SRC, SRC, BASE.replace('NORMALIZERS = {', 'OTHER = {'))

    def test_nonstandard_provider_refused(self):
        with self.assertRaises(SystemExit):
            p26b.decide(SRC, SRC, BASE + '\nCUSTOM = "live_football_api"\n')

    def test_duplicate_entry_refused(self):
        _, patched = p26b.decide(SRC, SRC, BASE)
        with self.assertRaises(SystemExit):
            p26b.decide(SRC, SRC, patched + p26b.ENTRY)


    def test_cli_dry_run_apply_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            source = root / "scripts/provider_audits/lfa_p26_normalizer.py"
            dest = root / "provider_data/normalizers/live_football_api.py"
            registry = root / "provider_data/normalizers/registry.py"
            source.parent.mkdir(parents=True)
            dest.parent.mkdir(parents=True)
            source.write_bytes(SRC)
            dest.write_bytes(SRC)
            registry.write_text(BASE)
            script = HERE / "lfa_p26b_reconcile.py"
            dry = subprocess.run([sys.executable, str(script)], cwd=root, capture_output=True, text=True)
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn('DRY RUN PASS', dry.stdout)
            self.assertEqual(registry.read_text(), BASE)
            applied = subprocess.run([sys.executable, str(script), '--apply'], cwd=root, capture_output=True, text=True)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            self.assertIn('P26B REGISTERED', applied.stdout)
            self.assertIn(p26b.ENTRY, registry.read_text())
            self.assertEqual(dest.read_bytes(), SRC)
            backups = list(dest.parent.glob('registry.py.p26b.*.bak'))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(), BASE)
            again = subprocess.run([sys.executable, str(script), '--apply'], cwd=root, capture_output=True, text=True)
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertIn('NO CHANGE NEEDED', again.stdout)
            self.assertEqual(len(list(dest.parent.glob('registry.py.p26b.*.bak'))), 1)

if __name__ == '__main__':
    unittest.main()
