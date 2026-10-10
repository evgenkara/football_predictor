from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.provider_research.all_providers_test_launch import (
    ENTRYPOINTS,
    credential_inventory,
    load_env,
    pfl_ids,
    sanitize_headers,
)


class AllProvidersLaunchTests(TestCase):
    def test_required_sources_are_in_inventory(self):
        self.assertTrue({"pfl_official", "jleague_official", "goal_api", "oddspapi"} <= set(ENTRYPOINTS))

    def test_credentials_are_boolean_and_never_exposed(self):
        value = "top-secret-value"
        result = credential_inventory({"GOAL_API_KEY": value})
        self.assertIs(result["goal_api"], True)
        self.assertNotIn(value, repr(result))

    def test_load_env_does_not_evaluate_shell(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("KEY=$(touch /tmp/never-run)\nQUOTED='literal value'\n", encoding="utf-8")
            self.assertEqual(load_env(path)["KEY"], "$(touch /tmp/never-run)")

    def test_headers_are_allowlisted(self):
        result = sanitize_headers({"Authorization": "secret", "X-RateLimit-Remaining": "7"})
        self.assertEqual(result, {"x-ratelimit-remaining": "7"})

    def test_pfl_fixture_ids_require_real_match_ids(self):
        payload = {"tours": [{"matches": [{"matchId": 1}, {"matchId": 2}, {}]}]}
        self.assertEqual(pfl_ids(payload), {"1", "2"})

    def test_live_canary_limit_is_one_per_implemented_provider(self):
        source = Path("scripts/provider_research/all_providers_test_launch.py").read_text(encoding="utf-8")
        self.assertNotIn("for attempt in range", source)
