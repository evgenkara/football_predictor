"""Safely execute selected API-Football target captures."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from data_collector.api_football.client import ApiFootballClient
from data_collector.api_football.quota import QuotaPaused
from data_collector.api_football.prospective import count_odds, parse_source_updated_at
from football.models import ExternalMatchId, ExternalProvider
from predictions.models import ApiFootballOddsSnapshot
from predictions.services.odds_foundation.expansion import target_window
from predictions.services.odds_foundation.operations import KYIV, build_operational_report


class CaptureBudgetPaused(Exception):
    pass


CLOSE_START_GUARD = timedelta(seconds=30)


def validate_execution_quota(plan, max_requests, today):
    """Fail closed unless the persistent quota ledger is current and bounded."""
    quota = plan["quota"]
    if not quota.get("ledger_valid") or not quota.get("ledger_path"):
        raise CommandError("Reliable API-Football quota ledger is required for --execute")
    if quota.get("ledger_day") != today.isoformat():
        raise CommandError("API-Football quota ledger is not current")
    if not quota.get("consumer") or quota.get("consumer_remaining") is None:
        raise CommandError("API-Football quota consumer accounting is incomplete")
    planned = min(int(plan["planned_requests"]), int(max_requests))
    if planned > quota["consumer_remaining"]:
        raise CommandError("Planned requests exceed the consumer quota balance")
    projected = quota["quota_remaining"] - planned
    if projected < quota["emergency_recovery_reserve"]:
        raise CommandError("Planned requests would breach the provider quota reserve")
    return projected


def target_can_start(target, now):
    closes_at = datetime.fromisoformat(target["closes_at"])
    margin = CLOSE_START_GUARD if target["cutoff"] == "CLOSE" else timedelta(0)
    return now + margin <= closes_at


def _rows(page):
    if not isinstance(page, dict) or not isinstance(page.get("response"), list):
        raise ValueError("Malformed API-Football odds response")
    return page["response"]


def _paging(page):
    paging = page.get("paging") or {}
    current = int(paging.get("current") or 1)
    total = int(paging.get("total") or 1)
    if current < 1 or total < current:
        raise ValueError("Invalid API-Football odds pagination")
    return current, total


def fetch_complete_receipt(client, fixture_id, guard):
    pages = []
    rows = []
    page_number = 1
    total = 1
    while page_number <= total:
        params = {"fixture": str(fixture_id)}
        if page_number > 1:
            params["page"] = page_number
        page = client.get("odds", params, use_cache=False, before_request=guard)
        current, page_total = _paging(page)
        if current != page_number or (pages and page_total != total):
            raise ValueError("Inconsistent API-Football odds pagination")
        total = page_total
        pages.append(page)
        rows.extend(_rows(page))
        page_number += 1
    raw = pages[0] if len(pages) == 1 else {
        "pagination": {"current": total, "total": total, "pages_captured": len(pages)},
        "pages": pages,
    }
    return raw, rows


def persist_target_receipt(*, target, raw_data, rows, captured_at):
    """Persist only a fully paginated, pre-cutoff receipt; first success wins."""
    link = ExternalMatchId.objects.select_related("match").get(
        match_id=target["fixture_id"], provider=ExternalProvider.API_FOOTBALL,
        external_id=target["provider_fixture_id"],
    )
    kickoff = link.match.start_timestamp
    window = target_window(kickoff, target["cutoff"])
    if captured_at >= kickoff or captured_at > window.closes_at:
        raise ValueError("Capture completed after the permitted target boundary")
    for row in rows:
        fixture = row.get("fixture") or {}
        if fixture.get("id") is not None and str(fixture["id"]) != str(link.external_id):
            raise ValueError("API-Football response fixture identity mismatch")
        observed = parse_datetime(str(fixture.get("date"))) if fixture.get("date") else None
        if observed is not None and observed != kickoff:
            raise ValueError("API-Football response kickoff mismatch")
    bookmaker_count, bet_count = count_odds(rows)
    values = {
        "fixture_id": str(link.external_id),
        "kickoff": kickoff,
        "captured_at": captured_at,
        "hours_to_kickoff": (kickoff - captured_at).total_seconds() / 3600,
        "available": bool(rows),
        "source_updated_at": parse_source_updated_at(rows),
        "bookmaker_count": bookmaker_count,
        "bet_count": bet_count,
        "raw_data": raw_data,
    }
    with transaction.atomic():
        existing = ApiFootballOddsSnapshot.objects.select_for_update().filter(
            match_id=link.match_id, snapshot_label=target["cutoff"],
        ).first()
        if existing and existing.available:
            return existing, False
        if existing:
            for field, value in values.items():
                setattr(existing, field, value)
            existing.save(update_fields=tuple(values))
            return existing, True
        return ApiFootballOddsSnapshot.objects.create(
            match_id=link.match_id, snapshot_label=target["cutoff"], **values,
        ), True


class Command(BaseCommand):
    help = "Capture due odds targets. Safe default is dry-run; --execute enables HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Explicitly request the default no-network mode")
        parser.add_argument("--execute", action="store_true", help="Permit provider HTTP and snapshot writes")
        parser.add_argument("--date", help="Europe/Kyiv date (YYYY-MM-DD); defaults to today")
        parser.add_argument("--max-requests", type=int, default=20)
        parser.add_argument("--provider", choices=("api_football", "oddspapi", "beton"), default="api_football")
        parser.add_argument("--beton-history-root", default="cache/beton_altenar/history")

    def handle(self, *args, **options):
        if options["dry_run"] and options["execute"]:
            raise CommandError("Choose either --dry-run or --execute")
        if options["max_requests"] < 0:
            raise CommandError("--max-requests must be >= 0")
        if options["execute"] and options["provider"] != "api_football":
            raise CommandError("OddsPapi remains shadow-only and BETON frequency remains independently controlled")
        try:
            target_date = date.fromisoformat(options["date"]) if options["date"] else datetime.now(KYIV).date()
        except ValueError as exc:
            raise CommandError("--date must be YYYY-MM-DD") from exc
        now = datetime.now(KYIV)
        report = build_operational_report(
            start_date=target_date, days=1, now=now,
            beton_history_root=options["beton_history_root"],
            max_requests=options["max_requests"],
        )
        plan = report["capture_plan"]
        selected = [
            row for row in plan["targets"]
            if row["affordable"] and row["disposition"] == "ACTIONABLE"
        ]
        if not options["execute"]:
            self.stdout.write(json.dumps({
                "dry_run": True,
                "provider": options["provider"],
                "planned_requests": plan["planned_requests"],
                "targets": selected,
            }, indent=2, sort_keys=True))
            return

        projected_remaining = validate_execution_quota(
            plan, options["max_requests"], datetime.now(UTC).date(),
        )

        client = ApiFootballClient()
        client.daily_reserve = plan["quota"]["emergency_recovery_reserve"]
        persisted = 0
        skipped = 0
        late_skipped = 0
        empty_receipts = 0
        complete_receipts = 0
        provider_errors = []
        attempted_targets = []
        quota_pause = None

        def guard():
            if client.request_count >= options["max_requests"]:
                raise CaptureBudgetPaused("max_requests")

        try:
            for target in selected:
                # Recheck exactly-once satisfaction immediately before HTTP.
                if ApiFootballOddsSnapshot.objects.filter(
                    match_id=target["fixture_id"], snapshot_label=target["cutoff"], available=True,
                ).exists():
                    skipped += 1
                    continue
                if not target_can_start(target, timezone.now()):
                    late_skipped += 1
                    continue
                try:
                    attempted_targets.append({
                        "fixture_id": target["fixture_id"],
                        "cutoff": target["cutoff"],
                        "provider_fixture_id": target["provider_fixture_id"],
                    })
                    raw_data, rows = fetch_complete_receipt(
                        client, target["provider_fixture_id"], guard,
                    )
                    _, changed = persist_target_receipt(
                        target=target, raw_data=raw_data, rows=rows, captured_at=timezone.now(),
                    )
                    persisted += int(changed)
                    complete_receipts += int(bool(rows))
                    empty_receipts += int(not rows)
                except CaptureBudgetPaused:
                    quota_pause = "max_requests"
                    break
                except QuotaPaused as exc:
                    quota_pause = exc.reason
                    break
                except Exception as exc:
                    provider_errors.append({
                        "fixture_id": target["fixture_id"],
                        "cutoff": target["cutoff"],
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                    })
        finally:
            client.close()
        self.stdout.write(json.dumps({
            "dry_run": False,
            "provider": "api_football",
            "requests_used": client.request_count,
            "planned_targets": len(selected),
            "attempted_targets": attempted_targets,
            "persisted_targets": persisted,
            "complete_receipts": complete_receipts,
            "empty_receipts": empty_receipts,
            "already_satisfied_skipped": skipped,
            "late_targets_skipped": late_skipped,
            "provider_errors": provider_errors,
            "quota_paused": quota_pause,
            "projected_remaining_before_run": projected_remaining,
            "quota_remaining_after_run": client.daily_remaining,
            "partial_receipts_persisted": 0,
        }, indent=2, sort_keys=True))
