"""Use PropLine free allowance for verified soccer RAW, not redundant polls.

Per half-hour service pass: 4 other league odds, 5 scoreboards, 1 ID
crosswalk (when stale), up to 6 final-match box scores. Combined with the
existing single-odds poll: max 17 calls per pass, 900 per rolling 24 hours.
Stores full native responses, explicitly excludes all unverified data from
models/product, never overwrites canonical goals or provider links.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from provider_data.models import (
    Provider, ProviderFetchRun, ProviderRawSnapshot, ProviderSnapshotCapability,
)
from provider_data.management.commands.collect_soccer_odds_feeds import _save_candidates
from provider_data.management.commands.collect_soccer_odds_feeds import (
    DEFAULT_SOCCER_SPORTS, MAX_BODY, _sports, SETTINGS,
)

BASE = "https://api.prop-line.com/v1"
DAILY_LIMIT = 900  # all PropLine collectors share one provider ledger
CYCLE_LIMIT = 16  # 4 odds + 5 scores + 1 ids + 6 stats = 16
KINDS = {
    "odds": ("odds", "prematch"),
    "scores": ("results", "postmatch"),
    "ids": ("fixtures", "unknown"),
    "stats": ("player_match_stats", "postmatch"),
}


def recent(provider, scope, minutes):
    return ProviderFetchRun.objects.filter(
        provider=provider, scope_key=scope,
        started_at__gte=timezone.now() - timedelta(minutes=minutes),
    ).exists()


def candidate_final_games(provider, sports, max_rows=160):
    """Only use official 'final' IDs collected from PropLine's own scoreboard."""
    values = ProviderRawSnapshot.objects.filter(
        provider=provider, capability="results",
        fetched_at__gte=timezone.now()-timedelta(days=7),
        semantic_status="success",
    ).order_by("-fetched_at").values_list("payload", "metadata")[:30]
    done = set(ProviderRawSnapshot.objects.filter(
        provider=provider, capability="player_match_stats",
        fetched_at__gte=timezone.now()-timedelta(days=14),
        semantic_status="success",
    ).values_list("request_key", flat=True))
    candidates = []
    seen = set()
    for payload, metadata in values:
        sport = (metadata or {}).get("sport")
        if sport not in sports:
            continue
        for row in payload if isinstance(payload, list) else []:
            if not isinstance(row, dict) or row.get("status") != "final":
                continue
            eid = str(row.get("id") or "")
            if not eid.isdigit() or len(eid) > 18:
                continue
            key = f"propline:stats:{sport}:{eid}"
            if key in done or key in seen or recent(provider, key, 720):
                continue
            seen.add(key)
            candidates.append((sport, eid))
            if len(candidates) >= max_rows:
                return candidates
    return candidates


def _one_request(kind, sport, *, event_id=None):
    """Admit and debit before HTTP, preserving free quota under concurrency."""
    key = os.getenv("MAGICSCORE_PROPLINE_API_KEY", "")
    if not key or os.getenv("MAGICSCORE_PROPLINE_ENABLED") == "0":
        return {"status":"KEY_MISSING_OR_DISABLED","http":0}
    scope = f"propline:{kind}:{sport}" + (f":{event_id}" if event_id else "")
    # Legacy odds collector uses odds:<sport>, preserved in the shared ledger.
    if kind == "odds" and recent(
        Provider.objects.get(slug="propline"), f"odds:{sport}", 25
    ):
        return {"status":"COOLDOWN","http":0}
    cooldown = {"odds":25, "scores":90, "ids":1440, "stats":720}[kind]
    if recent(Provider.objects.get(slug="propline"), scope, cooldown):
        return {"status":"COOLDOWN","http":0}
    # Never allow arbitrary URLs or IDs into requests.
    if sport not in _sports("propline"):
        return {"status":"UNKNOWN_SPORT","http":0}
    if kind == "stats" and (not event_id or not str(event_id).isdigit()):
        return {"status":"UNSAFE_EVENT_ID","http":0}
    url = BASE + f"/sports/{sport}"
    if kind == "odds":
        url += "/odds?" + urlencode({"markets":"h2h,spreads,totals"})
    elif kind == "scores":
        url += "/scores?" + urlencode({"days_from":7})
    elif kind == "ids":
        url += "/ids"
    elif kind == "stats":
        url += f"/events/{event_id}/stats"
    else:
        return {"status":"UNSUPPORTED","http":0}

    with transaction.atomic():
        p = Provider.objects.select_for_update().get(slug="propline")
        if not p.is_enabled:
            return {"status":"PROVIDER_DISABLED","http":0}
        now = timezone.now()
        n = (ProviderFetchRun.objects.filter(
            provider=p, started_at__gte=now-timedelta(hours=24)
        ).aggregate(n=Sum("request_count"))["n"] or 0)
        if n >= DAILY_LIMIT:
            return {"status":"LOCAL_DAILY_LIMIT","http":0}
        # The source's actual balance also protects us if other consumers
        # on the same API key are not represented in this local ledger.
        latest = ProviderRawSnapshot.objects.filter(
            provider=p, fetched_at__gte=now-timedelta(hours=24),
        ).order_by("-fetched_at").values_list("response_headers",flat=True).first()
        balance=(latest or {}).get("x-daily-remaining")
        try:
            if balance is not None and int(balance) <= 100:
                return {"status":"PROVIDER_QUOTA_RESERVE","http":0}
        except (ValueError,TypeError):
            pass
        if ProviderRawSnapshot.objects.filter(
            provider=p, fetched_at__gte=now-timedelta(hours=12),
            semantic_status__in=("forbidden","rate_limited"),
        ).exists():
            return {"status":"BLOCKED_PROVIDER","http":0}
        if ProviderFetchRun.objects.filter(
            provider=p, scope_key=scope,
            started_at__gte=now-timedelta(minutes=cooldown),
        ).exists():
            return {"status":"COOLDOWN","http":0}
        run = ProviderFetchRun.objects.create(
            provider=p, capability=KINDS[kind][0], scope_key=scope,
            scope={"sport":sport,"event_id":event_id,"kind":kind},
            request_count=1, status="running", started_at=now,
        )

    status = None
    body = b""
    safe_headers = {}
    try:
        with urlopen(Request(
            url, headers={"X-API-Key":key, "Accept":"application/json",
                          "User-Agent":"Magicscore/1.0"},
        ), timeout=18) as response:
            status = response.status
            body = response.read(MAX_BODY + 1)
            safe_headers = {k.lower():str(v) for k,v in response.headers.items()
                if k.lower() in ("x-daily-remaining","retry-after",
                                 "x-ratelimit-remaining")}
    except HTTPError as exc:
        status = exc.code
        # Never persist error bodies: they can echo authentication.
    except (URLError, TimeoutError, OSError):
        status = 0
    now = timezone.now()
    failure = False
    payload = {}
    if status == 200 and len(body) <= MAX_BODY:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeError):
            failure = True
    else:
        failure = True
    semantic = ("rate_limited" if status == 429 else
                "forbidden" if status in (401,403) else
                "error" if failure else
                "empty" if not payload else "success")
    # An empty response still creates an immutable receipt, with no fake values.
    if not isinstance(payload, (list,dict)):
        semantic = "error"
        payload = {}
    packed = json.dumps(payload,ensure_ascii=False,separators=(",",":")).encode()
    with transaction.atomic():
        p = Provider.objects.get(slug="propline")
        run.status = "success" if semantic in ("success","empty") else "failed"
        run.finished_at = now
        run.success_count = int(run.status=="success")
        run.error_count = int(run.status=="failed")
        run.metadata = {"status_code":status,"kind":kind,
                        "remaining":safe_headers.get("x-daily-remaining")}
        run.save(update_fields=["status","finished_at","success_count",
                                "error_count","metadata"])
        snapshot = ProviderRawSnapshot.objects.create(
            provider=p, fetch_run=run, capability=KINDS[kind][0],
            phase=KINDS[kind][1], endpoint=url,
            request_key=scope, fetched_at=now,
            external_match_id=str(event_id or ""),
            http_status=status or None, semantic_status=semantic,
            payload=payload if semantic in ("success","empty") else {},
            payload_size_bytes=len(packed),content_sha256=hashlib.sha256(packed).hexdigest(),
            response_headers=safe_headers,
            collector_version="propline_football_extended_v1",
            schema_version="native_json_v1",
            metadata={"sport":sport,"kind":kind,"model_eligible":False,
                      "causally_available_at":now.isoformat(),
                      "status":"source_raw_unverified"},
        )
        count = (len(payload) if isinstance(payload,list)
                 else len(payload.get("stats",[]))
                 if isinstance(payload,dict) and isinstance(payload.get("stats"),list)
                 else 0)
        ProviderSnapshotCapability.objects.create(
            snapshot=snapshot,capability=KINDS[kind][0],
            semantic_status=semantic,item_count=count,
            metadata={"kind":kind,"model_eligible":False},
        )
        matched = (_save_candidates(p,payload)
                   if kind in ("scores","odds") and semantic=="success"
                   and isinstance(payload,list) else 0)
    return {"status":semantic,"http":1,"snapshot_id":snapshot.pk,
            "rows":count,"identity_candidates":matched}


def collect_cycle(apply=False):
    sports = _sports("propline")
    if not sports or not os.getenv("MAGICSCORE_PROPLINE_API_KEY") or os.getenv(
        "MAGICSCORE_PROPLINE_ENABLED") == "0":
        return {"status":"KEY_MISSING_OR_DISABLED","http":0}
    p = Provider.objects.filter(slug="propline").first()
    if p is None or not p.is_enabled:
        return {"status":"NO_ENABLED_PROVIDER","http":0}
    tasks = []
    # Baseline collector already requests one sport per half-hour.
    for sport in sports[:5]:
        if not recent(p, f"odds:{sport}", 25):
            tasks.append(("odds",sport,None))
    # Keep the busiest current soccer competitions covered.
    for sport in sports[:5]:
        tasks.append(("scores",sport,None))
    # One crosswalk per cycle, all sports covered within five cycles.
    for sport in sports[:5]:
        if not recent(p, f"propline:ids:{sport}", 1440):
            tasks.append(("ids",sport,None))
            break
    # Data available only after a matching full-time scoreboard arrives.
    for sport, eid in candidate_final_games(p,sports)[:6]:
        tasks.append(("stats",sport,eid))

    counts={"planned":min(len(tasks),CYCLE_LIMIT),"http":0,
            "saved":0,"scores":0,"stats":0,"odds":0,"ids":0}
    if not apply:
        return counts
    # Reserve a half-hourly 16-call budget; one more call comes from old odds
    # poll. We stop on refusal; free quota always has a 100-call reserve.
    for kind,sport,eid in tasks[:CYCLE_LIMIT]:
        out = _one_request(kind,sport,event_id=eid)
        counts["http"] += out["http"]
        if out["http"]:
            time.sleep(0.26)  # stay below documented free 5 req/sec burst refill
        if out["status"] == "success":
            counts["saved"] += 1
            counts[kind] += 1
        elif out["status"] in (
            "LOCAL_DAILY_LIMIT","PROVIDER_QUOTA_RESERVE",
            "BLOCKED_PROVIDER","forbidden","rate_limited",
        ):
            counts["halt"] = out["status"]
            break
    return counts


class Command(BaseCommand):
    help = "Quota-guarded PropLine multi-league odds, historical scores, IDs, box scores."

    def add_arguments(self, parser):
        parser.add_argument("--apply",action="store_true")

    def handle(self,*args,**opts):
        result=collect_cycle(apply=bool(opts["apply"]))
        self.stdout.write("PROPLINE EXTENDED RAW: "+repr(result))
