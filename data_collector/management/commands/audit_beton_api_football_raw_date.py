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


OUTPUT_DIR = Path(
    "artifacts/odds_beton_identity_v1_2/"
    "forensic_api_football_day"
)


def resolve_api_key() -> tuple[str, str]:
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


def request_page(
    api_key: str,
    target_date: str,
    timezone: str,
    page: int | None = None,
) -> dict:
    params = {
        "date": target_date,
        "timezone": timezone,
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


def fixture_row(item: dict) -> dict:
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
        "Fetch and immutably save a raw API-Football local-day "
        "fixture universe for forensic identity audits."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--date",
            required=True,
            help="Local calendar date, e.g. 2026-09-30",
        )
        parser.add_argument(
            "--timezone",
            default="Europe/Kyiv",
        )

    def handle(self, *args, **options):
        target_date = options["date"]
        timezone = options["timezone"]

        api_key, key_source = resolve_api_key()
        captured_at = datetime.now().astimezone()

        first = request_page(
            api_key,
            target_date,
            timezone,
        )

        errors = first.get("errors") or {}
        if errors:
            raise CommandError(
                f"API-Football returned errors: {errors}"
            )

        paging = first.get("paging") or {}
        total_pages = int(paging.get("total") or 1)

        responses = [first]

        for page in range(2, total_pages + 1):
            response = request_page(
                api_key,
                target_date,
                timezone,
                page=page,
            )

            response_errors = response.get("errors") or {}
            if response_errors:
                raise CommandError(
                    f"API-Football page {page} returned errors: "
                    f"{response_errors}"
                )

            responses.append(response)

        raw_items = []
        for response in responses:
            raw_items.extend(response.get("response") or [])

        raw_rows = [
            fixture_row(item)
            for item in raw_items
        ]

        raw_ids = sorted(
            {
                str(row["api_fixture_id"])
                for row in raw_rows
                if row.get("api_fixture_id") is not None
            }
        )

        payload = {
            "schema_version":
                "beton_identity_v1_2_forensic_api_day_v1",
            "target_date": target_date,
            "timezone": timezone,
            "requested_at": captured_at.isoformat(),
            "raw_api_fixture_count": len(raw_ids),
            "raw_api_results": len(raw_items),
            "raw_api_pages": len(responses),
            "raw_api_paging": paging,
            "api_key_source": key_source,
            "fixtures": raw_rows,
            "raw_only_fixture_ids": raw_ids,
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
            f"{target_date}_"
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
            "API-FOOTBALL RAW DAY UNIVERSE — CAPTURE"
        )
        self.stdout.write("=" * 100)
        self.stdout.write(
            f"Target date:             {target_date}"
        )
        self.stdout.write(
            f"Timezone:                {timezone}"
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
            f"SHA256:                  {digest}"
        )
        self.stdout.write(
            f"OUTPUT:                  {output_path}"
        )
        self.stdout.write("NO DATABASE WRITES")
        self.stdout.write("")


if __name__ == "__main__":
    raise SystemExit(
        "Use: python manage.py audit_beton_api_football_raw_date ..."
    )
