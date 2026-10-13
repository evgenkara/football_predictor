"""Current J2/J3 official SFMS01->SFMS02 collection, zero real HTTP."""
from io import StringIO
import json
import tempfile
from datetime import datetime, timezone as py_timezone
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from provider_data.management.commands.discover_jleague_official_urls import (
    build_search_url, extract_sfms01_cards,
)
from provider_data.management.commands.collect_jleague_sfms02_recent import (
    capture,
)
from provider_data.models import Provider, ProviderRawSnapshot, ProviderFetchRun


SFMS01 = """
<html><table>
<tr><th>Season</th><th>Competition</th><th>Date</th><th>Score</th></tr>
<tr><td>2026/27</td><td>Ｊ２</td><td>26/10/03</td>
    <td><a href="/SFMS02/?match_card_id=34217">2-1</a></td></tr>
<tr><td>2026/27</td><td>Ｊ３</td><td>26/10/03</td>
    <td><a href="/SFMS02/?match_card_id=34216">0-0</a></td></tr>
<tr><td>2026/27</td><td>Ｊ２</td><td>26/10/17</td>
    <td> vs </td></tr>
<tr><td>2026/27</td><td>Ｊ２</td>
    <td><a href="/SFMS02/?match_card_id=UNTRUSTED">2-1</a></td></tr>
</table></html>
"""


class FakeResponse:
    status = 200
    headers = {"Content-Type": "text/html; charset=UTF-8"}
    def __init__(self):
        self.body = "<html>先発 控え SH CK FK</html>".encode()
    def read(self, limit):
        return self.body
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False


class JLeagueSFMS01CaptureTests(TestCase):
    def test_official_sfms01_discovers_native_match_card_ids(self):
        url = build_search_url("j2", 2026, 10)
        self.assertIn("SFMS01/search?", url)
        self.assertNotIn("match/search", url)
        rows = extract_sfms01_cards(SFMS01, "j2", 2026, 10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["match_card_id"], "34217")
        self.assertEqual(rows[0]["external_match_id"], "data:match_card:34217")
        self.assertEqual(
            rows[0]["match_url"],
            "https://data.j-league.or.jp/SFMS02/?match_card_id=34217",
        )
        self.assertEqual(extract_sfms01_cards(SFMS01, "j3", 2026, 10)[0]
                         ["match_card_id"], "34216")

    def test_current_match_capture_is_immutable_and_idempotent(self):
        Provider.objects.create(
            slug="jleague_official", name="JLeague", is_enabled=True,
        )
        with patch(
            "provider_data.management.commands.collect_jleague_sfms02_recent.store_raw_html",
            return_value=("jleague_official/2026/34217/example.gz", "abc"),
        ) as store, patch(
            "provider_data.management.commands.collect_jleague_sfms02_recent.urlopen",
            return_value=FakeResponse(),
        ) as http:
            first = capture("34217", 2026)
            second = capture("34217", 2026)
        self.assertEqual(first["status"], "RAW_SAVED")
        self.assertEqual(second["status"], "RAW_ALREADY_SAVED")
        self.assertEqual(http.call_count, 1)
        self.assertEqual(store.call_count, 1)
        snapshot = ProviderRawSnapshot.objects.get(pk=first["snapshot_id"])
        self.assertEqual(snapshot.external_match_id, "data:match_card:34217")
        self.assertEqual(snapshot.payload["identity_status"], "UNRESOLVED")
        self.assertFalse(snapshot.metadata["model_eligible"])
        self.assertTrue(snapshot.payload_ref.endswith(".gz"))
        self.assertEqual(ProviderRawSnapshot.objects.count(), 1)

    def test_default_preview_never_requests_html(self):
        with patch(
            "provider_data.management.commands.collect_jleague_sfms02_recent.urlopen",
        ) as http:
            out = StringIO()
            call_command(
                "collect_jleague_sfms02_recent", card_id="34217",
                year=2026, stdout=out,
            )
        http.assert_not_called()
        self.assertIn("HTTP=0", out.getvalue())

    def test_hub_uses_discovered_official_sfms02_not_legacy_nextjs(self):
        from provider_data.management.commands.sync_full_football_sources import _jleague
        now = datetime(2026, 10, 13, 18, 0, tzinfo=py_timezone.utc)
        provider = Provider.objects.create(
            slug="jleague_official", name="JLeague", is_enabled=True,
        )
        ProviderFetchRun.objects.create(
            provider=provider, capability="fixtures",
            scope_key="jleague_discovery:sfms01:j2:2026:10",
            started_at=now, request_count=1, status="success",
        )
        with tempfile.TemporaryDirectory() as root:
            manifest = Path(root) / "jleague_official/manifests/j2-2026-discovery.jsonl"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({
                "year": 2026, "month": 10, "league":"j2",
                "match_card_id":"34217",
                "external_match_id": "data:match_card:34217",
                "match_url": "https://data.j-league.or.jp/SFMS02/?match_card_id=34217",
            }) + "\n", encoding="utf-8")
            with patch.dict(
                "os.environ", {"MAGICSCORE_JLEAGUE_CAPTURE_ENABLED": "1"}
            ), patch(
                "provider_data.management.commands.sync_full_football_sources.raw_root",
                return_value=Path(root),
            ), patch(
                "provider_data.management.commands.sync_full_football_sources._run_command",
                return_value={"result":"executed","output":"RAW_SAVED"},
            ) as invoked:
                self.assertEqual(_jleague(now, apply=False), "MATCH_DETAIL_DUE")
                result = _jleague(now, apply=True)
        self.assertEqual(result["sfms02_card_id"], "34217")
        self.assertEqual(result["identity"], "PENDING_SAFE_LINK")
        self.assertEqual(invoked.call_args.args[0], "collect_jleague_sfms02_recent")
        self.assertEqual(invoked.call_args.kwargs["card_id"], "34217")

    def test_no_guessing_or_unbounded_card_id(self):
        with self.assertRaises(Exception):
            capture("34217?other=1", 2026)
        with self.assertRaises(Exception):
            capture("0", 2026)
