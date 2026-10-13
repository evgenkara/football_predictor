"""Bounded soccer odds capture: The Odds API + PropLine.

Every successful response is retained unchanged in ProviderRawSnapshot.
No direct canonical odds/model/product writes. Unambiguous match candidates
are marked safe but unverified until independently corroborated. Credentials
never enter Django logs, request metadata, or database.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone as dt_timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import Match
from provider_data.models import (
    Provider, ProviderFetchRun, ProviderRawSnapshot,
    ProviderSnapshotCapability, ProviderMatchLink,
)

MAX_BODY = 16_000_000
DEFAULT_SOCCER_SPORTS = (
    "soccer_epl,soccer_spain_la_liga,soccer_italy_serie_a,"
    "soccer_germany_bundesliga,soccer_france_ligue_one"
)
SETTINGS = {
    "the_odds_api": {
        "key_env": "MAGICSCORE_THE_ODDS_API_KEY",
        "enabled_env": "MAGICSCORE_THE_ODDS_API_ENABLED",
        "url": "https://api.the-odds-api.com/v4/sports/{sport}/odds",
        "limit": 380, "window_hours": 24 * 30,
        "min_spacing_minutes": 240,  # 4h cadence: at most ~360/500 credits per 30d
        "remaining_header": "x-requests-remaining",
        "params": {"regions": "eu", "markets": "h2h,totals",
                   "oddsFormat": "decimal"},
        "cost_ceiling": 2,
    },
    "propline": {
        "key_env": "MAGICSCORE_PROPLINE_API_KEY",
        "enabled_env": "MAGICSCORE_PROPLINE_ENABLED",
        "url": "https://api.prop-line.com/v1/sports/{sport}/odds",
        "limit": 900, "window_hours": 24,
        "min_spacing_minutes": 25,  # provider-wide 900/day; shared with extended collector
        "remaining_header": "x-daily-remaining",
        "params": {"markets": "h2h,totals"},
        "cost_ceiling": 1,
    },
}


def _sports(slug):
    env = ("MAGICSCORE_THE_ODDS_API_SPORTS" if slug == "the_odds_api"
           else "MAGICSCORE_PROPLINE_SPORTS")
    sports = [v.strip() for v in os.getenv(env, DEFAULT_SOCCER_SPORTS).split(",")]
    # Host/path injection impossible: accept only known soccer identifier shape.
    return [s for s in sports if s.startswith("soccer_")
            and s.replace("_", "").isalnum() and len(s) <= 60][:20]


def _last_remaining(provider, header, *, hours):

    last = ProviderFetchRun.objects.filter(
        provider=provider,
        metadata__quota_header=header,
        started_at__gte=timezone.now() - timedelta(hours=hours),
    ).order_by("-started_at", "-pk").values_list(
        "metadata", flat=True
    ).first()
    v = (last or {}).get("remaining")
    return v if type(v) is int and v >= 0 else None


def select_plan(slug, now=None):
    """Read-only admission; one sport per cycle, fee and remaining guarded."""
    now = now or timezone.now()
    config = SETTINGS[slug]
    # Supplying a credential plus the user's explicit collection request is
    # sufficient opt-in. An explicit =0 remains a hard kill switch.
    if os.getenv(config["enabled_env"]) == "0":
        return "PERMISSION_DISABLED", None
    if not os.getenv(config["key_env"]):
        return "KEY_MISSING", None
    sports = _sports(slug)
    if not sports:
        return "NO_SOCCER_SPORT", None
    p = Provider.objects.filter(slug=slug).first()
    if p and not p.is_enabled:
        return "PROVIDER_DISABLED", None
    if p:
        runs = ProviderFetchRun.objects.filter(
            provider=p,
            started_at__gte=now - timedelta(hours=config["window_hours"]),
        )
        total = runs.aggregate(n=Sum("request_count"))["n"] or 0
        # worst-case free-plan credits; no reliance on ambiguous header resets
        if slug == "the_odds_api":
            # Two markets x one EU region: charge conservatively by credits.
            # Provider-wide ledger also includes every other consumers' calls.
            spent = 0
            for count, metadata in runs.values_list("request_count","metadata"):
                meta = metadata if isinstance(metadata,dict) else {}
                observed = meta.get("credits_charged")
                spent += (observed if type(observed) is int and 0 <= observed <= 10
                          else count * config["cost_ceiling"])
            if spent + config["cost_ceiling"] > config["limit"]:
                return "LOCAL_QUOTA_CAP", None
        elif total + 1 > config["limit"]:
            return "LOCAL_QUOTA_CAP", None
        remaining = _last_remaining(p, config["remaining_header"],
                                    hours=config["window_hours"])
        if remaining is not None and remaining < config["cost_ceiling"] + 5:
            return "PROVIDER_QUOTA_LOW", None
        if ProviderRawSnapshot.objects.filter(
            provider=p, fetched_at__gte=now - timedelta(hours=6),
            semantic_status__in=("forbidden", "rate_limited"),
        ).exists():
            return "PROVIDER_BLOCKED", None
        # Hard *provider-wide* spacing, not one cooldown per sport. Otherwise
        # multiple soccer leagues could spend all monthly credits in a day.
        recent = ProviderFetchRun.objects.filter(
            provider=p, capability="odds",
            started_at__gte=now - timedelta(
                minutes=config["min_spacing_minutes"]
            ),
        ).exists()
        if recent:
            return "COOLDOWN", None
        # Least recently collected league first: fair rotation across leagues
        # within the free quota, not repeatedly requesting only EPL.
        history = (ProviderFetchRun.objects.filter(
            provider=p, capability="odds",
            scope_key__in=[f"odds:{sport}" for sport in sports],
        ).order_by("-started_at", "-pk").values_list(
            "scope_key", "started_at"
        ))
        latest = {}
        for scope, stamp in history.iterator(chunk_size=200):
            latest.setdefault(scope, stamp)
            if len(latest) == len(sports):
                break
        ranked = sorted(sports, key=lambda sport: (
            latest.get(f"odds:{sport}") or now - timedelta(days=36500),
            sports.index(sport),
        ))
        return "DUE", ranked[0]
    return "DUE", sports[0]


def _safe_int(s):
    try:
        return max(0, int(str(s)))
    except (ValueError, TypeError):
        return None


def _parse_kickoff(value):
    if not isinstance(value, str):
        return None
    dt = parse_datetime(value)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=dt_timezone.utc)
    return dt


def _normalize_name(name):
    # Strict comparison: preserve every letter, do not use fuzzy similarity.
    return " ".join(str(name or "").casefold().split())


def _match_candidate(row):
    kick = _parse_kickoff(row.get("commence_time"))
    home, away = row.get("home_team"), row.get("away_team")
    if not kick or not home or not away:
        return None
    near = Match.objects.filter(
        start_timestamp__gte=kick - timedelta(seconds=120),
        start_timestamp__lte=kick + timedelta(seconds=120),
    ).select_related("home_team", "away_team")[:150]
    possible = [m for m in near
                if _normalize_name(m.home_team.name) == _normalize_name(home)
                and _normalize_name(m.away_team.name) == _normalize_name(away)]
    return possible[0] if len(possible) == 1 else None


def _save_candidates(provider, payload):
    """Exact-name candidates stay UNVERIFIED; never overwrite canonical IDs."""
    linked = 0
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        match = _match_candidate(row)
        if match is None:
            continue
        eid = str(row["id"])[:128]
        other = ProviderMatchLink.objects.filter(
            provider=provider, external_match_id=eid
        ).first()
        if other is not None:
            continue
        if ProviderMatchLink.objects.filter(provider=provider, match=match).exists():
            continue
        ProviderMatchLink.objects.create(
            provider=provider, match=match, external_match_id=eid,
            external_home_name=str(row.get("home_team", ""))[:255],
            external_away_name=str(row.get("away_team", ""))[:255],
            source_kickoff=_parse_kickoff(row.get("commence_time")),
            is_safe=True, is_verified=False,
            evidence={"method": "exact_names_time_120s",
                      "status": "candidate_unverified",
                      "auto_promoted": False},
        )
        linked += 1
    return linked



def reserve_provider_request(slug):
    """Serialize admission and pre-debit credits before *any* HTTP attempt.

    Both collectors share the Provider row lock. Interrupted requests retain
    the debit, deliberately erring towards fewer free-plan calls.
    """
    config = SETTINGS[slug]
    if os.getenv(config["enabled_env"]) == "0" or not os.getenv(config["key_env"]):
        return ("PERMISSION_DISABLED" if os.getenv(config["enabled_env"]) == "0"
                else "KEY_MISSING"), None, None
    with transaction.atomic():
        provider, _ = Provider.objects.get_or_create(
            slug=slug,
            defaults={
                "name": "The Odds API" if slug == "the_odds_api" else "PropLine",
                "source_kind": "data_vendor", "is_enabled": True,
            },
        )
        provider = Provider.objects.select_for_update().get(pk=provider.pk)
        status, sport = select_plan(slug)
        if status != "DUE":
            return status, None, None
        run = ProviderFetchRun.objects.create(
            provider=provider, capability="odds",
            scope_key=f"odds:{sport}", scope={"sport": sport},
            request_count=1, status="running", started_at=timezone.now(),
            metadata={"reserved_before_http": True,
                      "quota_header": config["remaining_header"],
                      "credits_charged": config["cost_ceiling"]},
        )
        return "RESERVED", sport, run.pk


def store_provider_reply(slug, sport, data, status_code, headers, now=None, *, reservation_id=None):
    """Append-only snapshots; only sanitized provider quota headers persist."""
    now = now or timezone.now()
    config = SETTINGS[slug]
    provider, _ = Provider.objects.get_or_create(
        slug=slug, defaults={
            "name": ("The Odds API" if slug == "the_odds_api" else "PropLine"),
            "source_kind": "data_vendor",
            "is_enabled": True,
        }
    )
    safe = {k.lower(): str(v) for k, v in headers.items()
            if k.lower() in ("x-requests-remaining", "x-requests-used",
                             "x-requests-last", "x-daily-remaining",
                             "x-daily-used", "x-daily-limit", "x-daily-reset",
                             "retry-after")}
    remaining = _safe_int(safe.get(config["remaining_header"]))
    payload = data if isinstance(data, list) else (
        data if isinstance(data, dict) else {}
    )
    rows = (payload if isinstance(payload, list)
            else payload.get("data", payload.get("events", [])))
    rows = rows if isinstance(rows, list) else []
    semantic = ("success" if status_code == 200 and rows else
                "empty" if status_code == 200 else
                "rate_limited" if status_code == 429 else
                "forbidden" if status_code in (401, 403) else "error")
    # Persist only JSON-safe full response; never persist request URL/key.
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > MAX_BODY:
        raise ValueError("Odds response exceeds bounded RAW storage size")
    with transaction.atomic():
        meta = {"quota_header": config["remaining_header"],
                "remaining": remaining, "http_status": status_code,
                "credits_charged": (_safe_int(safe.get("x-requests-last"))
                 if slug == "the_odds_api" else 1)}
        if reservation_id is not None:
            run = ProviderFetchRun.objects.select_for_update().get(
                pk=reservation_id, provider=provider, capability="odds",
                scope_key=f"odds:{sport}", status="running",
            )
            # Missing/invalid cost headers must never erase the reservation.
            if meta["credits_charged"] is None:
                meta["credits_charged"] = config["cost_ceiling"]
            run.status = "success" if status_code == 200 else "failed"
            run.finished_at = timezone.now()
            run.success_count = int(status_code == 200)
            run.error_count = int(status_code != 200)
            run.metadata = {**(run.metadata or {}), **meta}
            run.save(update_fields=[
                "status", "finished_at", "success_count", "error_count", "metadata",
            ])
        else:
            run = ProviderFetchRun.objects.create(
                provider=provider, capability="odds",
                scope_key=f"odds:{sport}", scope={"sport": sport},
                started_at=now, finished_at=timezone.now(),
                status="success" if status_code == 200 else "failed",
                request_count=1, success_count=int(status_code == 200),
                error_count=int(status_code != 200), metadata=meta,
            )
        snapshot = ProviderRawSnapshot.objects.create(
            provider=provider, fetch_run=run,
            capability="odds", phase="prematch",
            endpoint=config["url"].format(sport=sport), request_key=f"odds:{sport}",
            fetched_at=now, http_status=status_code, semantic_status=semantic,
            payload=payload, payload_size_bytes=len(raw),
            content_sha256=hashlib.sha256(raw).hexdigest(),
            response_headers=safe, collector_version="soccer_odds_raw_v1",
            schema_version="native_json_v1",
            metadata={"sport": sport, "model_eligible": False,
                      "quote_promotion": "pending_verified_identity",
                      "response_rows": len(rows)},
        )
        ProviderSnapshotCapability.objects.create(
            snapshot=snapshot, capability="odds",
            semantic_status=semantic, item_count=len(rows),
            metadata={"sport": sport, "provider": slug,
                      "model_eligible": False},
        )
        linked = _save_candidates(provider, rows) if status_code == 200 else 0
    return {"http": 1, "status": semantic, "rows": len(rows),
            "match_candidates": linked, "snapshot_id": snapshot.pk}


def record_transport_failure(slug, sport, reason, *, reservation_id=None):
    """Debit exactly one attempted request even when no usable JSON arrived."""
    with transaction.atomic():
        provider, _ = Provider.objects.get_or_create(
            slug=slug, defaults={
                "name": ("The Odds API" if slug == "the_odds_api" else "PropLine"),
                "source_kind": "data_vendor",
            }
        )
        if reservation_id is not None:
            run = ProviderFetchRun.objects.select_for_update().get(
                pk=reservation_id, provider=provider, capability="odds",
                scope_key=f"odds:{sport}", status="running",
            )
            run.status = "failed"
            run.finished_at = timezone.now()
            run.error_count = 1
            run.metadata = {**(run.metadata or {}),
                            "failure_type": reason, "no_body_saved": True}
            run.save(update_fields=[
                "status", "finished_at", "error_count", "metadata",
            ])
        else:
            ProviderFetchRun.objects.create(
                provider=provider, capability="odds",
                scope_key=f"odds:{sport}", scope={"sport": sport},
                started_at=timezone.now(), finished_at=timezone.now(),
                status="failed", request_count=1, error_count=1,
                metadata={"failure_type": reason, "no_body_saved": True},
            )


def collect(slug):
    state, sport, reservation_id = reserve_provider_request(slug)
    if state != "RESERVED":
        return {"status": state, "http": 0}
    config = SETTINGS[slug]
    key = os.environ[config["key_env"]]
    params = dict(config["params"])
    headers = {"Accept": "application/json", "User-Agent": "Magicscore/1.0"}
    if slug == "the_odds_api":
        params["apiKey"] = key
    else:
        headers["X-API-Key"] = key
    address = config["url"].format(sport=sport) + "?" + urlencode(params)
    req = Request(address, headers=headers)
    try:
        with urlopen(req, timeout=18) as response:
            status = response.status
            body = response.read(MAX_BODY + 1)
            head = dict(response.headers)
    except HTTPError as exc:
        status = exc.code
        body = exc.read(MAX_BODY + 1)
        head = dict(exc.headers or {})
    except (URLError, TimeoutError, OSError):
        record_transport_failure(slug, sport, "network",
                                 reservation_id=reservation_id)
        return {"http": 1, "status": "NETWORK_ERROR_LOGGED"}
    if len(body) > MAX_BODY:
        record_transport_failure(slug, sport, "oversize",
                                 reservation_id=reservation_id)
        return {"http": 1, "status": "TOO_LARGE_LOGGED"}
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeError, ValueError):
        payload = {"_response_parse_error": True, "_http_status": status}
    if status != 200:
        # Failure body may echo request credentials: only sanitized metadata.
        payload = {"http_status": status, "error_type": "provider_response_error"}
    outcome = store_provider_reply(
        slug, sport, payload, status, head, reservation_id=reservation_id
    )
    if status in (401, 403, 429):
        outcome["status"] = "STOP_" + str(status)
    return outcome


class Command(BaseCommand):
    help = "Safely collect native soccer odds RAW (default preview; no promotion)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--source", choices=tuple(SETTINGS) + ("all",),
                            default="all")

    def handle(self, *args, **opts):
        slugs = list(SETTINGS) if opts["source"] == "all" else [opts["source"]]
        for slug in slugs:
            if opts["apply"]:
                result = collect(slug)
            else:
                reason, sport = select_plan(slug)
                result = {"status": reason, "sport": sport, "http": 0}
            self.stdout.write(f"SOCCER ODDS RAW: {slug} {result}")
