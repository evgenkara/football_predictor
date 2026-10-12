from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    load_snapshot_api_context,
)


TARGET_DATE = "2026-10-01"
TIMEZONE = "Europe/Kyiv"

CONTEXT_PATH = Path(
    "cache/beton_altenar/history/2026/09/"
    "20260930T184456646722Z_tomorrow.api_context.json"
)

OUTPUT_DIR = Path(
    "artifacts/odds_beton_identity_v1_2/"
    "forensic_api_football_day"
)


def _resolve_api_key() -> tuple[str, str]:
    preferred = (
        "API_FOOTBALL_KEY",
        "API_FOOTBALL_API_KEY",
        "API_SPORTS_KEY",
        "API_SPORTS_API_KEY",
    )

    for name in preferred:
        value = os.environ.get(name)
        if value:
            return value, f"env:{name}"

        if hasattr(settings, name):
            value = getattr(settings, name)
            if isinstance(value, str) and value:
                return value, f"django_settings:{name}"

    # Last-resort discovery without printing secret values.
    for name in dir(settings):
        upper = name.upper()
        if "FOOTBALL" in upper and "KEY" in upper:
            value = getattr(settings, name, None)
            if isinstance(value, str) and len(value) >= 20:
                return value, f"django_settings:{name}"

    raise CommandError(
        "API-Football key not found. "
        "Expected API_FOOTBALL_KEY / API_FOOTBALL_API_KEY "
        "or equivalent Django setting."
    )


def _request_page(api_key: str, page: int | None = None) -> dict:
    params = {
        "date": TARGET_DATE,
        "timezone": TIMEZONE,
    }

    if page is not None:
        params["page"] = str(page)

    url = (
        "https://v3.football.api-sports.io/fixtures?"
        + urlencode(params)
    )

    request = Request(
        url,
        method="GET",
        headers={
            "x-apisports-key": api_key,
        },
    )

    with urlopen(request, timeout=30) as response:
        body = response.read()
        return json.loads(body.decode("utf-8"))


def _fixture_row(item: dict) -> dict:
    fixture = item.get("fixture") or {}
    league = item.get("league") or {}
    teams = item.get("teams") or {}
    home = teams.get("home") or {}
    away = teams.get("away") or {}

    return {
        "api_fixture_id": fixture.get("id"),
        "kickoff": fixture.get("date"),
        "status": (fixture.get("status") or {}).get("short"),
        "home_id": home.get("id"),
        "home_name": home.get("name"),
        "away_id": away.get("id"),
        "away_name": away.get("name"),
        "league_id": league.get("id"),
        "league_name": league.get("name"),
        "country": league.get("country"),
        "season": league.get("season"),
        "round": league.get("round"),
    }


class Command(BaseCommand):
    help = (
        "Forensic raw API-Football day-universe audit. "
        "HTTP only, no DB writes."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--context",
            default=str(CONTEXT_PATH),
        )

    def handle(self, *args, **options):
        context_path = Path(options["context"])

        if not context_path.exists():
            raise CommandError(
                f"missing API context: {context_path}"
            )

        context = load_snapshot_api_context(context_path)

        if context.status != ApiContextStatus.AVAILABLE_VALID:
            raise CommandError(
                f"invalid API context: {context.status}"
            )

        db_rows = context.fixtures
        db_ids = {
            str(row["api_fixture_id"])
            for row in db_rows
            if row.get("api_fixture_id") is not None
        }

        api_key, key_source = _resolve_api_key()

        captured_at = datetime.now().astimezone()

        first = _request_page(api_key)

        errors = first.get("errors") or {}
        if errors:
            raise CommandError(
                f"API-Football returned errors: {errors}"
            )

        paging = first.get("paging") or {}
        total_pages = int(paging.get("total") or 1)

        responses = [first]

        for page in range(2, total_pages + 1):
            responses.append(
                _request_page(api_key, page=page)
            )

        raw_items = []
        for response in responses:
            response_errors = response.get("errors") or {}
            if response_errors:
                raise CommandError(
                    f"API-Football page error: {response_errors}"
                )
            raw_items.extend(response.get("response") or [])

        raw_rows = [
            _fixture_row(item)
            for item in raw_items
        ]

        raw_ids = {
            str(row["api_fixture_id"])
            for row in raw_rows
            if row.get("api_fixture_id") is not None
        }

        raw_only = raw_ids - db_ids
        db_only = db_ids - raw_ids
        overlap = raw_ids & db_ids

        payload = {
            "schema_version":
                "beton_identity_v1_2_forensic_api_day_v1",
            "target_date": TARGET_DATE,
            "timezone": TIMEZONE,
            "requested_at": captured_at.isoformat(),
            "context_path": str(context_path),
            "context_status": str(context.status),
            "db_context_fixture_count": len(db_ids),
            "raw_api_fixture_count": len(raw_ids),
            "raw_api_results": len(raw_items),
            "raw_api_pages": len(responses),
            "raw_api_paging": paging,
            "overlap_count": len(overlap),
            "raw_only_count": len(raw_only),
            "db_only_count": len(db_only),
            "api_key_source": key_source,
            "fixtures": raw_rows,
            "raw_only_fixture_ids": sorted(raw_only),
            "db_only_fixture_ids": sorted(db_only),
        }

        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")

        digest = hashlib.sha256(canonical).hexdigest()
        payload["report_sha256"] = digest

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

        stem = (
            f"{TARGET_DATE}_"
            f"{captured_at.astimezone().strftime('%Y%m%dT%H%M%S%z')}"
        )

        output_path = OUTPUT_DIR / f"{stem}.json"

        output_path.write_text(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ) + "\n",
            encoding="utf-8",
        )

        self.stdout.write("=" * 100)
        self.stdout.write(
            "API-FOOTBALL RAW DAY UNIVERSE — FORENSIC AUDIT"
        )
        self.stdout.write("=" * 100)
        self.stdout.write(
            f"Target date:             {TARGET_DATE}"
        )
        self.stdout.write(
            f"Timezone:                {TIMEZONE}"
        )
        self.stdout.write(
            f"DB API context:          {len(db_ids)}"
        )
        self.stdout.write(
            f"RAW API fixtures:        {len(raw_ids)}"
        )
        self.stdout.write(
            f"RAW API results:         {len(raw_items)}"
        )
        self.stdout.write(
            f"RAW API pages:           {len(responses)}"
        )
        self.stdout.write(
            f"DB ↔ RAW overlap:        {len(overlap)}"
        )
        self.stdout.write(
            f"RAW-only:                {len(raw_only)}"
        )
        self.stdout.write(
            f"DB-only:                 {len(db_only)}"
        )
        self.stdout.write(
            f"SHA256:                  {digest}"
        )

        self.stdout.write("")
        self.stdout.write("-" * 100)
        self.stdout.write("RAW-ONLY API FIXTURES")
        self.stdout.write("-" * 100)

        for row in sorted(
            raw_rows,
            key=lambda r: (
                str(r.get("kickoff") or ""),
                str(r.get("api_fixture_id") or ""),
            ),
        ):
            if str(row["api_fixture_id"]) not in raw_only:
                continue

            self.stdout.write(
                f'{row["api_fixture_id"]} | '
                f'{row["home_name"]} — {row["away_name"]} | '
                f'{row["kickoff"]} | '
                f'league={row["league_id"]} '
                f'{row["league_name"]} | '
                f'country={row["country"]}'
            )

        self.stdout.write("")
        self.stdout.write("-" * 100)
        self.stdout.write("DB-ONLY API FIXTURES")
        self.stdout.write("-" * 100)

        for row in sorted(
            db_rows,
            key=lambda r: (
                str(r.get("kickoff_utc") or ""),
                str(r.get("api_fixture_id") or ""),
            ),
        ):
            if str(row["api_fixture_id"]) not in db_only:
                continue

            self.stdout.write(
                f'{row["api_fixture_id"]} | '
                f'{row["canonical_home_name"]} — '
                f'{row["canonical_away_name"]} | '
                f'{row["kickoff_utc"]} | '
                f'league={row.get("api_league_id")} '
                f'{row.get("api_league_name")}'
            )

        self.stdout.write("")
        self.stdout.write("-" * 100)
        self.stdout.write(
            f"REPORT: {output_path}"
        )
        self.stdout.write("-" * 100)

        self.stdout.write(
            self.style.SUCCESS(
                "FORENSIC API UNIVERSE AUDIT COMPLETE — "
                "NO DATABASE WRITES"
            )
        )
