"""Offline proof: free odds runs only from clean canonical local main."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
class FreeOddsDeliveryWrapperTests(unittest.TestCase):
    def run_wrapper(self, *, branch="main", ancestor=True, behind=False, changed="", dirty="", fail=""):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = root / "base"
            wt = root / "main"
            mockbin = root / "bin"
            (base / ".venv/bin").mkdir(parents=True)
            (base / "logs").mkdir()
            (base / "scripts").mkdir()
            (base / "scripts/magicscore_delivery_mainline_guard.sh").write_text(
                (REPO / "scripts/magicscore_delivery_mainline_guard.sh").read_text()
            )
            wt.mkdir()
            mockbin.mkdir()
            git = mockbin / "git"
            git.write_text(
                '#!/usr/bin/env bash\n'
                'if [[ "$3" == branch && "$4" == --show-current ]]; then\n'
                '  echo "$TEST_BRANCH"\n'
                'elif [[ "$3" == rev-parse && "$4" == --verify ]]; then\n'
                '  [[ "$5" == origin/main ]]\n'
                'elif [[ "$3" == merge-base && "$4" == --is-ancestor ]]; then\n'
                '  if [[ "$5" == origin/main ]]; then [[ "$TEST_ANCESTOR" == 1 ]];\n'
                '  else [[ "$TEST_BEHIND" == 1 ]]; fi\n'
                'elif [[ "$3" == diff && "$4" == --name-only ]]; then\n'
                '  printf "%s" "$TEST_CHANGED"\n'
                'elif [[ "$3" == status ]]; then\n'
                '  printf "%s" "$TEST_DIRTY"\n'
                'else\n'
                '  echo "UNEXPECTED GIT COMMAND" >&2; exit 9\n'
                'fi\n'
            )
            git.chmod(0o755)
            runner = base / ".venv/bin/python"
            runner.write_text(
                '#!/usr/bin/env bash\n'
                'echo "$*" >> "$TEST_LOG"\n'
                'if [[ "$*" == *"$TEST_FAIL"* && -n "$TEST_FAIL" ]]; then exit 42; fi\n'
                'exit 0\n'
            )
            runner.chmod(0o755)
            source = (REPO / "scripts/magicscore_free_odds_from_delivery.sh").read_text()
            source = source.replace(
                "BASE=/data/projects/football_predictor", f"BASE={base}", 1,
            ).replace(
                "WT=/data/projects/football_predictor", f"WT={wt}", 1,
            )
            script = root / "wrapper.sh"
            script.write_text(source)
            log = root / "calls.txt"
            env = {
                **os.environ,
                "PATH": str(mockbin) + ":" + os.environ["PATH"],
                "MAGICSCORE_FREE_ODDS_COLLECT_ENABLED": "1",
                "TEST_BRANCH": branch,
                "TEST_ANCESTOR": "1" if ancestor else "0",
                "TEST_BEHIND": "1" if behind else "0",
                "TEST_CHANGED": changed,
                "TEST_DIRTY": dirty,
                "TEST_LOG": str(log),
                "TEST_FAIL": fail,
            }
            proc = subprocess.run(
                ["bash", str(script)], env=env,
                capture_output=True, text=True, timeout=10,
            )
            calls = log.read_text().splitlines() if log.exists() else []
            return proc, calls

    def test_clean_main_descending_from_origin_runs(self):
        result, calls = self.run_wrapper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 3)

    def test_first_source_failure_does_not_skip_other_sources(self):
        result, calls = self.run_wrapper(fail="--source the_odds_api")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(calls), 3)
        self.assertIn("FAILED source=the_odds_api", result.stderr)
        self.assertIn("OK source=propline_extended", result.stdout)

    def test_non_main_branch_fails_closed_without_provider_calls(self):
        result, calls = self.run_wrapper(branch="feature")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, [])

    def test_diverged_main_fails_closed_without_provider_calls(self):
        result, calls = self.run_wrapper(ancestor=False)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, [])

    def test_remote_main_ahead_unrelated_change_does_not_disable_collection(self):
        result, calls = self.run_wrapper(ancestor=False, behind=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 3)
        self.assertIn("protected delivery dependencies unchanged", result.stdout)

    def test_remote_main_ahead_dependency_change_stays_blocked(self):
        result, calls = self.run_wrapper(
            ancestor=False, behind=True, changed="provider_data/models.py\\n"
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, [])
        self.assertIn("remote main changed delivery dependencies", result.stderr)

    def test_tracked_code_change_fails_closed_without_provider_calls(self):
        result, calls = self.run_wrapper(dirty=" M scripts/runtime.py\n")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, [])



class FreeOddsActualGitGuardTests(unittest.TestCase):
    def test_ignores_odds_work_in_progress_but_not_free_odds_commands(self):
        """Real Git pathspec check; no providers, DB or running services."""
        source = (REPO / "scripts/magicscore_free_odds_from_delivery.sh").read_text()
        excluded = ":(exclude)data_collector/management/commands/collect_api_football_odds.py"
        self.assertIn("'" + excluded + "'", source)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*args):
                return subprocess.run(
                    ["git", "-C", str(root), *args],
                    check=True, capture_output=True, text=True,
                ).stdout

            git("init", "-q")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            odds = root / "data_collector/management/commands/collect_api_football_odds.py"
            free = root / "provider_data/management/commands/collect_soccer_odds_feeds.py"
            artifact = root / "artifacts/model_arena/prospective.json"
            for path in (odds, free, artifact):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("original", encoding="utf-8")
            git("add", ".")
            git("commit", "-qm", "baseline")

            guard = (
                "status", "--porcelain", "--untracked-files=no", "--",
                ".", ":(exclude)artifacts/**", excluded,
            )
            odds.write_text("in-progress API Football odds fix", encoding="utf-8")
            artifact.write_text("live prospective report", encoding="utf-8")
            self.assertEqual(git(*guard), "")

            free.write_text("modified Free Odds source", encoding="utf-8")
            self.assertIn("collect_soccer_odds_feeds.py", git(*guard))


class MainDeliveryGuardSourceTests(unittest.TestCase):
    def test_m1_and_m2_follow_main_without_immutable_sha_pin(self):
        """M1 checks Git inline; M2 delegates to its bounded preflight helper."""
        m1 = (REPO / "scripts/magicscore_bsd_history_auto_push.sh").read_text()
        for expected in (
            "branch --show-current",
            "merge-base --is-ancestor origin/main HEAD",
            "':(exclude)artifacts/**'",
        ):
            self.assertIn(expected, m1)
        self.assertNotIn('rev-parse HEAD)" =', m1)

        m2 = (REPO / "scripts/magicscore_m2_fair_provider_push.sh").read_text()
        self.assertIn('source "$BASE/scripts/magicscore_m2_delivery_preflight.sh"', m2)
        self.assertIn('m2_delivery_preflight "$WT" || exit 1', m2)
        self.assertNotIn('rev-parse HEAD)" =', m2)

        preflight = (
            REPO / "scripts/magicscore_m2_delivery_preflight.sh"
        ).read_text()
        for expected in (
            "branch --show-current",
            "merge-base --is-ancestor origin/main HEAD",
            "merge-base --is-ancestor HEAD origin/main",
            "M2_DELIVERY_CRITICAL_PATHS=(",
            'status --porcelain --untracked-files=no',
            "':(exclude)artifacts/**'",
            "updated delivery dependencies require checkout update",
        ):
            self.assertIn(expected, preflight)
        self.assertNotIn('rev-parse HEAD)" =', preflight)

    def test_cutover_removes_stale_delivery_pin_environment(self):
        source = (REPO / "deploy/install_main_runtime_cutover.sh").read_text()
        self.assertIn("-u MAGICSCORE_BSD_M1_DELIVERY_SHA", source)
        self.assertIn("-u MAGICSCORE_M2_FAIR_SHA", source)


if __name__ == "__main__":
    unittest.main()
