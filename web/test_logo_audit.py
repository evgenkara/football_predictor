import hashlib
import json
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone as django_timezone
from PIL import Image

from football.models import ExternalTeamId, Match, Season, Team, Tournament
from web.services.logo_audit import (
    HTTP_FORBIDDEN,
    HTTP_MISSING,
    INVALID_IMAGE,
    KNOWN_PLACEHOLDER,
    KNOWN_PLACEHOLDER_SHA256,
    LICENSE_UNCLEAR,
    NETWORK_ERROR,
    RATE_LIMITED,
    UNVERIFIED,
    WRONG_IDENTITY,
    LogoAuditRecord,
    NetworkProbe,
    apply_http_result,
    fetch_logo,
    load_jsonl_checkpoint,
    summarize,
)


def png_bytes(color="lime"):
    output = BytesIO()
    Image.new("RGBA", (8, 6), color=color).save(output, format="PNG")
    return output.getvalue()


def audit_record(**overrides):
    values = {
        "team_id": 1,
        "team_name": "Audit FC",
        "provider": "api_football",
        "provider_team_id": "101",
        "candidate_logo_url": (
            "https://media.api-sports.io/football/teams/101.png"
        ),
        "resolution_source": "api_football_constructed",
        "http_status": None,
        "content_type": None,
        "content_length": None,
        "image_width": None,
        "image_height": None,
        "sha256": None,
        "known_placeholder": False,
        "asset_available": False,
        "identity_verified": False,
        "usage_permission": "unclear",
        "audit_status": UNVERIFIED,
        "checked_at": "2026-10-08T00:00:00Z",
    }
    values.update(overrides)
    return LogoAuditRecord(**values)


class LogoAuditResponseTests(SimpleTestCase):
    def test_stage2c_generic_shield_fingerprint_is_known_placeholder(self):
        self.assertIn(
            "b602abdd01273f6dd29855a6aed585747243148768da4a5a54e3cebd9989fd36",
            KNOWN_PLACEHOLDER_SHA256,
        )

    def test_http_200_known_placeholder_is_not_valid_logo(self):
        content = png_bytes("grey")
        digest = hashlib.sha256(content).hexdigest()

        with patch(
            "web.services.logo_audit.KNOWN_PLACEHOLDER_SHA256",
            {digest},
        ):
            result = apply_http_result(
                audit_record(),
                status_code=200,
                headers={"content-type": "image/png"},
                content=content,
            )

        self.assertEqual(result.audit_status, KNOWN_PLACEHOLDER)
        self.assertEqual(result.sha256, digest)
        self.assertFalse(result.asset_available)

    def test_invalid_mime_and_invalid_image_bytes(self):
        wrong_mime = apply_http_result(
            audit_record(),
            status_code=200,
            headers={"content-type": "text/html"},
            content=b"<html></html>",
        )
        wrong_bytes = apply_http_result(
            audit_record(),
            status_code=200,
            headers={"content-type": "image/png"},
            content=b"not-a-png",
        )

        self.assertEqual(wrong_mime.audit_status, INVALID_IMAGE)
        self.assertEqual(wrong_bytes.audit_status, INVALID_IMAGE)

    def test_http_error_statuses_are_distinct(self):
        expectations = {
            403: HTTP_FORBIDDEN,
            404: HTTP_MISSING,
            429: RATE_LIMITED,
        }

        for status_code, expected in expectations.items():
            with self.subTest(status_code=status_code):
                result = apply_http_result(
                    audit_record(),
                    status_code=status_code,
                    headers={"content-type": "text/plain"},
                    content=b"",
                )
                self.assertEqual(result.audit_status, expected)

    def test_valid_image_without_verified_identity_remains_unverified(self):
        result = apply_http_result(
            audit_record(),
            status_code=200,
            headers={"content-type": "image/png"},
            content=png_bytes(),
        )

        self.assertEqual(result.audit_status, UNVERIFIED)
        self.assertTrue(result.asset_available)
        self.assertEqual((result.image_width, result.image_height), (8, 6))

    def test_verified_identity_without_usage_permission_is_license_unclear(self):
        result = apply_http_result(
            audit_record(identity_verified=True),
            status_code=200,
            headers={"content-type": "image/png"},
            content=png_bytes(),
        )

        self.assertEqual(result.audit_status, LICENSE_UNCLEAR)

    def test_network_timeout_is_transient_network_error(self):
        class TimeoutClient:
            def stream(self, method, url):
                raise httpx.ReadTimeout("audit timeout")

        result = fetch_logo(TimeoutClient(), audit_record())

        self.assertEqual(result.audit_status, NETWORK_ERROR)
        self.assertIsNone(result.http_status)
        self.assertEqual(result.error, "ReadTimeout")

    def test_duplicate_url_uses_one_request_and_rate_limit_waits(self):
        calls = []
        sleeps = []
        times = iter((10.0, 10.25, 11.0))

        def fetcher(record):
            calls.append(record.candidate_logo_url)
            return apply_http_result(
                record,
                status_code=200,
                headers={"content-type": "image/png"},
                content=png_bytes(),
            )

        probe = NetworkProbe(
            fetcher,
            request_interval=1.0,
            sleeper=sleeps.append,
            clock=lambda: next(times),
        )
        first = probe.inspect(audit_record())
        duplicate = probe.inspect(audit_record(team_id=2))
        second_url = probe.inspect(
            audit_record(
                team_id=3,
                candidate_logo_url=(
                    "https://media.api-sports.io/football/teams/103.png"
                ),
            )
        )

        self.assertEqual(first.sha256, duplicate.sha256)
        self.assertEqual(second_url.http_status, 200)
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [0.75])

    def test_jsonl_checkpoint_reuses_only_fresh_http_success(self):
        record = audit_record(
            http_status=200,
            checked_at="2026-10-08T00:00:00Z",
        ).to_dict()

        with TemporaryDirectory() as directory:
            path = Path(directory) / "audit.jsonl"
            path.write_text(json.dumps(record) + "\n", encoding="utf-8")
            by_team, by_url = load_jsonl_checkpoint(
                path,
                now=datetime(
                    2026,
                    10,
                    9,
                    tzinfo=timezone.utc,
                ),
            )

        self.assertIn(1, by_team)
        self.assertIn(record["candidate_logo_url"], by_url)


class LogoAuditCommandTests(TestCase):
    def test_public_scope_prioritizes_frequently_displayed_teams(self):
        from web.management.commands.audit_team_logos import team_queryset

        frequent = Team.objects.create(name="Frequent FC")
        occasional = Team.objects.create(name="Occasional FC")
        opponent = Team.objects.create(name="Opponent FC")
        tournament = Tournament.objects.create(name="Public League")
        season = Season.objects.create(
            tournament=tournament,
            name="2026",
        )
        now = django_timezone.now()
        for offset in (1, 2, 3):
            Match.objects.create(
                home_team=frequent,
                away_team=opponent,
                tournament=tournament,
                season=season,
                start_timestamp=now + timedelta(days=offset),
            )
        Match.objects.create(
            home_team=occasional,
            away_team=opponent,
            tournament=tournament,
            season=season,
            start_timestamp=now + timedelta(days=4),
        )

        selected = list(
            team_queryset(scope="public", limit=2)
            .values_list("id", flat=True)
        )

        self.assertEqual(selected, [opponent.pk, frequent.pk])

    def test_summary_reports_repeated_available_image_hashes(self):
        first = audit_record(
            asset_available=True,
            audit_status=UNVERIFIED,
            sha256="same-image",
        ).to_dict()
        second = audit_record(
            team_id=2,
            asset_available=True,
            audit_status=UNVERIFIED,
            sha256="same-image",
        ).to_dict()

        summary = summarize([first, second])

        self.assertEqual(summary["REPEATED_IMAGE_HASHES"], 1)
        self.assertEqual(summary["REPEATED_IMAGE_RECORDS"], 2)

    def test_no_network_audit_is_resumable_and_does_not_write_database(self):
        team = Team.objects.create(name="Read Only FC")
        ExternalTeamId.objects.create(
            team=team,
            provider="api_football",
            external_id="700001",
        )

        with TemporaryDirectory() as directory:
            output = Path(directory) / "audit.jsonl"
            stdout = StringIO()

            with patch("httpx.Client") as client, CaptureQueriesContext(
                connection
            ) as queries:
                call_command(
                    "audit_team_logos",
                    "--no-network",
                    "--team-ids",
                    str(team.pk),
                    "--output",
                    str(output),
                    stdout=stdout,
                )

            first_lines = output.read_text(encoding="utf-8").splitlines()
            call_command(
                "audit_team_logos",
                "--no-network",
                "--team-ids",
                str(team.pk),
                "--output",
                str(output),
                stdout=StringIO(),
            )
            second_lines = output.read_text(encoding="utf-8").splitlines()

        client.assert_not_called()
        self.assertEqual(len(first_lines), 1)
        self.assertEqual(second_lines, first_lines)
        self.assertFalse(
            any(
                query["sql"].lstrip().upper().startswith(
                    ("INSERT", "UPDATE", "DELETE")
                )
                for query in queries.captured_queries
            )
        )
        self.assertTrue(Team.objects.filter(pk=team.pk).exists())

    def test_malformed_provider_id_and_registry_identity_are_isolated(self):
        malformed = Team.objects.create(name="Malformed FC")
        malformed_identity = ExternalTeamId.objects.create(
            team=malformed,
            provider="api_football",
            external_id="not-an-id",
        )
        malformed._audit_external_ids = [malformed_identity]

        registry_team = Team.objects.create(
            id=672,
            name="Wrong Registry Identity",
        )
        wrong_identity = ExternalTeamId.objects.create(
            team=registry_team,
            provider="api_football",
            external_id="999999",
        )
        registry_team._audit_external_ids = [wrong_identity]

        from web.services.logo_audit import build_team_record

        self.assertEqual(
            build_team_record(malformed).audit_status,
            WRONG_IDENTITY,
        )
        self.assertEqual(
            build_team_record(registry_team).audit_status,
            WRONG_IDENTITY,
        )

    def test_resume_from_filters_on_canonical_team_id(self):
        first = Team.objects.create(name="First Resume FC")
        second = Team.objects.create(name="Second Resume FC")

        with TemporaryDirectory() as directory:
            output = Path(directory) / "resume.jsonl"
            call_command(
                "audit_team_logos",
                "--no-network",
                "--resume-from",
                str(second.pk),
                "--team-ids",
                f"{first.pk},{second.pk}",
                "--output",
                str(output),
                stdout=StringIO(),
            )
            records = [
                json.loads(line)
                for line in output.read_text(encoding="utf-8").splitlines()
            ]

        self.assertEqual([record["team_id"] for record in records], [second.pk])

    def test_release_preflight_requires_every_logo_runtime_asset(self):
        deploy = Path("deploy/magicscore_release_deploy.sh").read_text(
            encoding="utf-8"
        )
        required = (
            "requirements.txt",
            "web/static_version.py",
            "web/services/media.py",
            "web/services/logo_registry.py",
            "web/services/logo_audit.py",
            "web/management/__init__.py",
            "web/management/commands/__init__.py",
            "web/management/commands/audit_team_logos.py",
            "web/data/team_logo_registry.json",
            "web/data/unavailable_team_logos.json",
            "web/static/web/team-logos/26451.png",
            "web/static/web/team-logos/ATTRIBUTION.md",
        )

        for path in required:
            with self.subTest(path=path):
                self.assertIn(f'"{path}"', deploy)
