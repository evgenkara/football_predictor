"""Unified, failure-isolated provider collection and normalization driver.

One existing systemd timer is reused; production API-Football and BSD retain
their own quotas/timers. This runner never bypasses permission/admission flags.
All provider HTTP uses existing source-specific collectors, except verified
The Odds API/PropLine native RAW-only odds collectors.

Per-provider status is explicit: collected, due, existing_timer, blocked or
not_configured. A clean systemd exit is NOT a claim of full provider coverage.
"""
from __future__ import annotations

import io
import json
import os
from datetime import timedelta
from pathlib import Path
from collections import Counter

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone

from provider_data.models import Provider, ProviderFetchRun, ProviderRawSnapshot
from provider_data.raw_storage import raw_root

MAX_SOURCE_JOURNAL = 200


def _provider(slug):
    return Provider.objects.filter(slug=slug).first()


def _run_command(name, **kwargs):
    out, err = io.StringIO(), io.StringIO()
    try:
        call_command(name, stdout=out, stderr=err, **kwargs)
        return {"result": "executed", "output": out.getvalue()[-MAX_SOURCE_JOURNAL:]}
    except Exception as exc:
        # No credentials or raw body ever printed; exception messages from
        # external collectors are cropped and deliberately not persisted.
        return {"result": "failed", "type": type(exc).__name__}


def _recent_run(provider, scope, now, hours):
    return ProviderFetchRun.objects.filter(
        provider=provider, scope_key=scope,
        started_at__gte=now-timedelta(hours=hours)
    ).exists()


def _pfl(now, *, apply):
    """Official PFL board: 6 responses in one bounded transaction, daily."""
    p = _provider("pfl_official")
    if not p:
        return "UNREGISTERED"
    # Existing PFL collector explicitly requires staging/disabled mode:
    # its successful writes cannot mutate product canonical fixtures.
    if p.is_enabled:
        return "COLLECTOR_ADMISSION_MISMATCH"
    if _recent_run(p, "pfl_official:fixtures", now, 18):
        return "COOLDOWN"
    if not apply:
        return "DUE_6_ENDPOINTS"
    return _run_command("collect_pfl_official", apply=True, sleep=0.7)


def _jleague(now, *, apply):
    """J2/J3 current-month discovery followed by one match page per cycle."""
    p = _provider("jleague_official")
    if p is None or not p.is_enabled:
        return "PROVIDER_DISABLED"
    # The existing registered/enabled J.League official collector has already
    # been used for archived SFMS02 capture. Preserve an explicit =0 kill switch,
    # rather than requiring an extra opt-in to accumulate the current season.
    if os.getenv("MAGICSCORE_JLEAGUE_CAPTURE_ENABLED", "1") != "1":
        return "PERMISSION_DISABLED"
    # Preserve legacy p0-forensic cap by using <=1 detail per cycle.
    year, month = now.year, now.month
    for league in ("j2", "j3"):
        scope = f"jleague_discovery:sfms01:{league}:{year}:{month}"
        manifest = raw_root() / "jleague_official" / "manifests" / f"{league}-{year}-discovery.jsonl"
        if not _recent_run(p, scope, now, 48):
            if not apply:
                return "DISCOVERY_DUE"
            run = ProviderFetchRun.objects.create(
                provider=p, capability="fixtures", scope_key=scope,
                scope={"year": year, "month": month, "league": league},
                request_count=1, status="running",
            )
            result = _run_command("discover_jleague_official_urls",
                                  league=league, year=year, month=month,
                                  max_months=1, sleep=0)
            run.status = ("success" if result["result"] == "executed" else "failed")
            run.finished_at = timezone.now()
            run.error_count = int(run.status == "failed")
            run.success_count = int(run.status == "success")
            run.save(update_fields=["status","finished_at","error_count","success_count"])
            return {"discovery": league, **result}
        if not manifest.exists():
            continue
        known = set(ProviderRawSnapshot.objects.filter(
            provider=p, endpoint__contains=f"/{league}/{year}/"
        ).values_list("endpoint", flat=True))
        known_ids = set(ProviderRawSnapshot.objects.filter(
            provider=p, request_key__startswith="data_detail:",
            semantic_status="success",
        ).values_list("external_match_id", flat=True))
        count = ProviderFetchRun.objects.filter(
            provider=p,
            scope_key__startswith=f"jleague_detail:{year}:{month}",
            started_at__gte=now-timedelta(hours=24),
        ).count()
        if count >= 4:
            return "DAILY_DETAIL_CAP"
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("year") != year or row.get("month") != month:
                continue
            url = row.get("match_url") or ""
            if (not (
                    url.startswith("https://www.jleague.jp/")
                    or url.startswith("https://data.j-league.or.jp/SFMS02/")
                )
                    or url in known
                    or row.get("external_match_id") in known_ids
                    or not row.get("external_match_id")):
                continue
            eid = str(row["external_match_id"])
            attempt = f"jleague_detail:{year}:{month}:{eid}"
            if _recent_run(p, attempt, now, 48):
                continue
            if not apply:
                return "MATCH_DETAIL_DUE"
            run = ProviderFetchRun.objects.create(
                provider=p, capability="fixtures", scope_key=attempt,
                scope={"league":league, "year":year, "month":month},
                request_count=1, status="running",
            )
            if url.startswith("https://data.j-league.or.jp/SFMS02/"):
                card_id = str(row.get("match_card_id") or "")
                if not card_id.isdigit():
                    continue
                res = _run_command(
                    "collect_jleague_sfms02_recent",
                    card_id=card_id, year=year, apply=True,
                )
                # Official SFMS02 rows are retained immutably. Do not
                # auto-resolve Japanese team names against English aliases.
                # Existing safe ProviderMatchLink verification is required
                # before typed statistics / model features can be written.
                run.status = ("success" if res["result"] == "executed"
                              else "failed")
                run.finished_at = timezone.now()
                run.success_count = int(run.status == "success")
                run.error_count = int(run.status == "failed")
                run.save(update_fields=[
                    "status", "finished_at", "success_count", "error_count",
                ])
                return {"sfms02_card_id":card_id, "identity":"PENDING_SAFE_LINK",
                        **res}
            res = _run_command("collect_jleague_official_match", url=url, timeout=18)
            # Only a newly saved full official page may enter the existing
            # identity + normalization pipeline. Resolve extremely strictly;
            # the existing resolver still leaves is_verified=False.
            if res["result"] == "executed":
                snapshot = ProviderRawSnapshot.objects.filter(
                    provider=p, endpoint=url,
                ).order_by("-pk").first()
                if snapshot is not None:
                    from provider_data.models import ProviderMatchLink
                    known = ProviderMatchLink.objects.filter(
                        provider=p, external_match_id=snapshot.external_match_id
                    ).first()
                    if known is None:
                        _run_command(
                            "resolve_jleague_official_matches",
                            snapshot_id=snapshot.pk, apply=True,
                            min_score=0.99, min_margin=0.25,
                            max_kickoff_minutes=5,
                        )
                    verified = ProviderMatchLink.objects.filter(
                        provider=p, external_match_id=snapshot.external_match_id,
                        is_safe=True, match__status="finished",
                    ).exists()
                    if verified:
                        _run_command(
                            "normalize_jleague_official_match",
                            snapshot_id=snapshot.pk, apply=True,
                        )
            run.status = "success" if res["result"] == "executed" else "failed"
            run.finished_at = timezone.now()
            run.success_count = int(run.status=="success")
            run.error_count = int(run.status=="failed")
            run.save(update_fields=["status","finished_at","success_count","error_count"])
            return {"match_detail":eid, **res}
    return "NO_NEW_MATCH_PAGES"


def _normalized(*, apply):
    if not apply:
        return "PREVIEW_ONLY"
    results = {}
    # Existing normalizers and projections, no new provider HTTP.
    # Keep the existing per-cycle CPU bound while covering the three-day
    # finished-match Product Sync window for M1 offline replay.
    results["bsd"] = _run_command(
        "normalize_bsd_football_details", apply=True, limit=40,
        recent_hours=72)
    # GOAL links must be independently verified *before* normalization and
    # product projection, never promoted from a typed row alone. HTTP=0.
    results["goal_identity"] = _run_command(
        "verify_goal_api_identity", apply=True, limit=200)
    results["goal_jleague"] = _run_command(
        "normalize_stored_provider_details", apply=True,
        limit=40, no_project=True)
    results["promiedos"] = _run_command(
        "project_promiedos_match_statistics", apply=True)
    results["multisource"] = _run_command(
        "project_verified_multisource_details", apply=True,
        historical_days=3)
    results["beton_altenar"] = _run_command(
        "normalize_beton_altenar_history", apply=True, limit=2)
    results["free_odds_identity"] = _run_command(
        "verify_free_soccer_odds_identity", apply=True, limit=300)
    results["free_odds"] = _run_command(
        "materialize_free_soccer_odds", apply=True, limit=30)
    # Free official First / Second A / Second B league TV crests already
    # exist in immutable standings RAW: no new calls to pfl.ua.
    results["pfl_logos"] = _run_command(
        "project_pfl_official_logos", apply=True)
    return results


def _beton_health(now):
    """BETON immutable RAW lives in files, not ProviderRawSnapshot."""
    from datetime import datetime, timedelta
    history = Path(settings.BASE_DIR) / "cache/beton_altenar/history"
    normalized = Path(settings.BASE_DIR) / "cache/beton_altenar/normalized"
    recent = 0
    last = None
    total = 0
    for path in history.rglob("*.meta.json") if history.exists() else ():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            stamp = datetime.fromisoformat(str(payload["captured_at"]))
            if stamp.tzinfo is None:
                continue
        except (OSError, TypeError, ValueError, KeyError):
            continue
        total += 1
        if stamp <= now and stamp >= now - timedelta(hours=24):
            recent += 1
        if last is None or stamp > last:
            last = stamp
    done = sum(1 for _ in normalized.glob("*.jsonl")) if normalized.exists() else 0
    return {
        "enabled": None,  # Timer state is managed by systemd, not this DB.
        "archive_present": bool(total),
        "storage": "immutable_beton_file_snapshots",
        "total": total,
        "last_24h": recent,
        "last_raw": last.isoformat() if last else None,
        "normalized_snapshots": done,
        "native_fields": "all_events_markets_odds_competitors_categories_champs",
    }


def _snapshot_health(slug, now):
    """Use the correct persisted store for each source, not assumed RAW names."""
    if slug == "beton_altenar":
        return _beton_health(now)
    if slug == "api_football":
        # API-Football's established production capture is RawMatchData,
        # independent of the provider_data append-only observation registry.
        from football.models import RawMatchData
        qs = RawMatchData.objects.filter(provider="api_football")
        latest = qs.order_by("-fetched_at").values_list("fetched_at",flat=True).first()
        return {
            "enabled": True,
            "last_24h": qs.filter(fetched_at__gte=now-timedelta(hours=24)).count(),
            "last_raw": latest.isoformat() if latest else None,
            "storage": "football.RawMatchData",
        }
    p = _provider(slug)
    if p is None:
        return {"enabled": False, "total": 0, "last_raw": None, "last_24h": 0}
    qs = ProviderRawSnapshot.objects.filter(provider=p)
    latest = qs.order_by("-fetched_at").values_list("fetched_at", flat=True).first()
    return {
        "enabled": bool(p.is_enabled),
        "last_24h": qs.filter(fetched_at__gte=now-timedelta(hours=24)).count(),
        "last_raw": latest.isoformat() if latest else None,
    }


class Command(BaseCommand):
    help = "One quota-safe full-source cycle, with measurable RAW provenance."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--normalize", action="store_true")
        parser.add_argument("--collect-only", action="store_true",
                            help="Network collectors only; offline normalizer has its own timer")
        parser.add_argument("--skip-free-odds", action="store_true",
                            help="Use separate PropLine/The Odds API scheduled collector")
        parser.add_argument(
            "--offline-only", action="store_true",
            help="Existing RAW -> verified typed facts/product; absolutely no provider HTTP",
        )

    def handle(self, *args, **opts):
        now = timezone.now()
        applying = bool(opts["apply"])

        if opts["offline_only"] and opts["collect_only"]:
            from django.core.management.base import CommandError
            raise CommandError("--offline-only and --collect-only are exclusive")

        # Timer-safe mode. Never call external collectors in this branch.
        # Treat failed substeps as a failed systemd run rather than claiming
        # a successful product update just because the parent exited zero.
        if opts["offline_only"]:
            from django.core.management.base import CommandError
            details = _normalized(apply=applying)
            roster = (_run_command(
                "project_bsd_stored_rosters", apply=True, limit=100,
            ) if applying else "PREVIEW_ONLY")
            self.stdout.write(
                "OFFLINE NINE-SOURCE: HTTP=0 normalizers=%r bsd_rosters=%r" %
                (details, roster)
            )
            failed = [
                name for name, value in [
                    *details.items(), ("bsd_rosters", roster),
                ] if isinstance(value, dict) and value.get("result") == "failed"
            ]
            if failed:
                raise CommandError(
                    "Offline stages failed: " + ", ".join(failed)
                )
            return

        results = {
            # Avoid duplicating production quota consumers.
            "api_football": "EXISTING_QUOTA_CONTROLLED_COLLECTOR",
            "api_team_squads": _run_command("collect_api_football_team_squads",
                                            apply=applying),
            "api_team_enrichment": _run_command(
                "collect_api_football_team_enrichment", apply=applying,
            ),
            "bsd_football": "EXISTING_LIVE_AND_HISTORICAL_COLLECTORS",
            "bsd_missing_profiles": (
                _run_command("collect_bsd_auxiliary",apply=True)
                if applying else "BSD_SQUADS_FORM_COACH_TRANSFERS_MISSING_FIRST_READY"
            ),
            "beton_altenar": "EXISTING_TODAY_3_AND_TOMORROW_4_IMMUTABLE_TIMERS",
            "goal_api": _run_command("collect_source_raw_gaps", apply=applying)
                        if applying else "INCREMENTAL_COLLECTOR_READY",
            "promiedos": ("CONSENT_GATE_ON" if
                           os.getenv("MAGICSCORE_PROMIEDOS_LIVE_ENABLED")=="1"
                           else "CONSENT_GATE_OFF"),
            "pfl_official": _pfl(now, apply=applying),
            "pfl_registered_rosters": _run_command(
                "collect_pfl_team_rosters", apply=applying),
            "jleague_official": _jleague(now, apply=applying),
            "the_odds_api": ("SEPARATE_ODDS_TIMER" if opts["skip_free_odds"]
                             else _run_command(
                                 "collect_soccer_odds_feeds",
                                 apply=applying, source="the_odds_api")),
            "propline": ("SEPARATE_ODDS_TIMER" if opts["skip_free_odds"]
                        else _run_command("collect_soccer_odds_feeds",
                                          apply=applying, source="propline")),
            "propline_extended": ("SEPARATE_ODDS_TIMER" if opts["skip_free_odds"]
                                 else _run_command("collect_propline_extended",
                                                   apply=applying)),
        }
        # Convert already retained BSD native squad RAW to verified canonical
        # Team Center rosters without any additional provider requests.
        if not opts["collect_only"]:
            results["bsd_roster_product"] = _run_command(
                "project_bsd_stored_rosters", apply=applying, limit=100,
            )
        if opts["collect_only"]:
            pass  # Offline projection is exclusively handled by its own timer.
        elif opts["normalize"]:
            results["normalizers"] = _normalized(apply=applying)
        elif applying:
            # Previously this path normalized only BETON. Connect existing
            # verified BSD/GOAL/J.League/Promiedos RAW on every regular tick,
            # no extra provider HTTP. The separate GOAL normalizer remains
            # idempotent, so production's current timer need not change.
            results["normalizers"] = _normalized(apply=True)
        for slug, result in results.items():
            self.stdout.write(f"FULL SOURCE: {slug} {result}")
        if opts["collect_only"]:
            from django.core.management.base import CommandError
            failures = [name for name, item in results.items()
                        if isinstance(item, dict) and item.get("result") == "failed"]
            if failures:
                raise CommandError("Collection errors: " + ", ".join(failures))
        if applying and not opts["collect_only"]:
            for slug in (
                "api_football", "bsd_football", "beton_altenar",
                "goal_api", "promiedos",
                "jleague_official", "pfl_official", "the_odds_api", "propline",
            ):
                self.stdout.write(
                    "SOURCE RAW HEALTH: %s %s" % (
                        slug, _snapshot_health(slug, timezone.now()))
                )
