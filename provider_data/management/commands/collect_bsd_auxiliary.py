"""Collect missing independent BSD squad/availability, form, coach and transfers.

READ ONLY by default. In --apply mode captures at most ONE official BSD HTTP
response per run. Shares existing BSD filesystem lock and 720/day quota with
the production enrichment service. 403/429 stop; unknown identities remain RAW.
Does not write model features or canonical odds. Current squad projected to
Team.raw_data ONLY when the native BSD team identity is independently verified.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
from datetime import datetime, timedelta, timezone as utc
from pathlib import Path

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from football.models import Team
from provider_data.adapters.bsd_football import BSDClient
from provider_data.models import (
    Provider, ProviderEntityLink, ProviderFetchRun, ProviderRawSnapshot,
    ProviderSnapshotCapability,
)
from provider_data.management.commands.collect_bsd_global_enrichment import quota_remaining

LOCAL_DAILY_CAP = 48
SHARED_DAILY_CAP = 720
PROVIDER_RESERVE = 250
MAX_RESPONSE_BYTES = 8_000_000
SPECS = (
    ("squad", "player_identity", "team_squad", 3),
    ("players", "player_identity", "team_players_fallback", 7),
    ("form", "prematch_context", "team_form", 1),
    ("profile", "team_identity", "team_profile", 14),
    ("transfers", "player_identity", "team_transfers", 7),
)


def _rows(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("players", "squad", "results", "data"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


from web.services.player_nationality import country_code

def squad_from_response(payload, *, team_external_id, captured_at):
    """No guessed players, no static roster from a prior matchday XI."""
    rows = _rows(payload)
    players, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        player = row.get("player") if isinstance(row.get("player"), dict) else row
        rid = player.get("id") or player.get("player_id")
        name = str(player.get("name") or player.get("player_name") or "").strip()
        if not name or not str(rid or "").isdigit() or str(rid) in seen:
            continue
        seen.add(str(rid))
        players.append({
            "id": int(rid),
            "name": name,
            "number": player.get("shirt_number", player.get("number")),
            "position": str(player.get("position") or ""),
            "age": player.get("age"),
            "photo": str(player.get("photo") or player.get("photo_url") or ""),
            "nationality": country_code(
                player.get("nationality") or player.get("citizenship")
                or player.get("country")
            ) or "",
            "availability": str(row.get("availability") or ""),
            "injury_type": str(row.get("injury_type") or ""),
            "injury_expected_return": row.get("injury_expected_return"),
        })
    if not 11 <= len(players) <= 100:
        return None
    return {
        "provider": "bsd_football", "team_external_id": str(team_external_id),
        "captured_at": captured_at.isoformat(), "count": len(players),
        "players": players, "source": "/api/v2/teams/{id}/squad/",
        "identity_verified": True,
    }


def _verified_team(provider, native_id):
    content_type = ContentType.objects.get_for_model(Team)
    return ProviderEntityLink.objects.filter(
        provider=provider, entity_type="team", external_id=str(native_id),
        is_verified=True, decision="accepted",
        canonical_content_type=content_type, canonical_object_id__isnull=False,
    ).values_list("canonical_object_id", flat=True).first()


def _quota_state(provider, now):
    day = now.astimezone(utc.utc).replace(hour=0,minute=0,second=0,microsecond=0)
    runs = ProviderFetchRun.objects.filter(
        provider=provider, started_at__gte=day,started_at__lte=now,
    )
    if runs.filter(status="running",started_at__gte=now-timedelta(minutes=75)).exists():
        return "OTHER_BSD_COLLECTION_ACTIVE"
    rows = ProviderRawSnapshot.objects.filter(
        provider=provider, fetched_at__gte=day, fetched_at__lte=now,
    )
    if rows.filter(http_status=403).exists():
        return "PROVIDER_FORBIDDEN"
    if rows.filter(http_status=429,
                   fetched_at__gte=now-timedelta(hours=2)).exists():
        return "PROVIDER_COOLDOWN_429"
    used = max(runs.aggregate(n=Sum("request_count"))["n"] or 0, rows.count())
    if used >= SHARED_DAILY_CAP:
        return "SHARED_DAILY_CAP"
    if runs.filter(scope_key__startswith="bsd:aux:",
                   started_at__gte=day).count() >= LOCAL_DAILY_CAP:
        return "AUX_DAILY_CAP"
    newest = rows.order_by("-fetched_at","-pk").values_list(
        "response_headers",flat=True
    ).first()
    left=quota_remaining(newest or {})
    if left is not None and left <= PROVIDER_RESERVE:
        return "BSD_RESERVE"
    return "READY"


def choose_due(provider, now=None):
    now=now or timezone.now()
    # Team identifiers come from the existing BSD catalog, NOT guessed from
    # canonical API-Football identifiers. Unverified teams can build research RAW.
    links = ProviderEntityLink.objects.filter(
        provider=provider,entity_type="team",external_id__regex=r"^[0-9]+$"
    ).order_by("-is_verified","last_seen_at","pk").values_list(
        "external_id","is_verified"
    )[:400]
    # An incomplete full-squad response (e.g. 8 players) triggers the
    # documented paginated /players/?team_id= fallback on a later cycle.
    # Do not promote 8 known people as a complete club roster.
    incomplete = set()
    latest_squads = ProviderRawSnapshot.objects.filter(
        provider=provider,
        collector_version="bsd_auxiliary_roster_form_v1",
        request_key__startswith="bsd:aux:squad:",
        semantic_status="success",
    ).order_by("-fetched_at","-pk").values_list(
        "external_team_id", "payload"
    )[:1000]
    seen_squads = set()
    for team_id, payload in latest_squads:
        if team_id in seen_squads:
            continue
        seen_squads.add(team_id)
        if 0 < len(_rows(payload)) < 11:
            incomplete.add(team_id)

    # One bounded ledger query rather than 4 SQL reads per known BSD team.
    latest_by_scope = {}
    recent_runs = ProviderFetchRun.objects.filter(
        provider=provider,scope_key__startswith="bsd:aux:"
    ).order_by("-started_at","-pk").values_list(
        "scope_key","started_at"
    )[:15000]
    for key, started in recent_runs.iterator(chunk_size=500):
        latest_by_scope.setdefault(key, started)
    candidates = []
    for native_id, verified in links:
        if int(native_id) <= 0:
            continue
        for priority, (kind, capability, label, days) in enumerate(SPECS):
            scope=f"bsd:aux:{kind}:{native_id}"
            latest = latest_by_scope.get(scope)
            if latest and latest > now - timedelta(days=days):
                continue
            if kind == "squad":
                path=f"/teams/{native_id}/squad/"
                params={}
            elif kind == "players":
                if native_id not in incomplete:
                    continue
                path="/players/"
                params={"team_id":int(native_id),"limit":200,"offset":0}
            elif kind == "form":
                path=f"/teams/{native_id}/form/"
                params={"last":10}
            elif kind == "profile":
                path=f"/teams/{native_id}/"
                params={}
            else:
                path="/transfers/"
                params={"team_id":native_id,"limit":100}
            candidates.append((
                0 if verified else 1,
                -1 if kind == "players" and native_id in incomplete else 0,
                latest or now - timedelta(days=3650),
                priority,native_id,kind,capability,scope,path,params,
            ))
    if not candidates:
        return None
    item=min(candidates,key=lambda x:(x[0],x[1],x[2],x[3],x[4],x[5]))
    return {
        "native_id":item[4],"kind":item[5],"capability":item[6],
        "scope":item[7],"path":item[8],"params":item[9],
    }


def run_once(*,apply=False):
    p=Provider.objects.filter(slug="bsd_football",is_enabled=True).first()
    if not p:
        return {"status":"BSD_PROVIDER_DISABLED","http":0}
    now=timezone.now()
    if not apply:
        due=choose_due(p,now)
        return {"status":"DUE" if due else "NO_MISSING_DATA",
                "kind":due["kind"] if due else None,"http":0}
    lock_path=Path(settings.BASE_DIR)/"logs/magicscore_bsd_enrichment_safe.lock"
    lock_path.parent.mkdir(parents=True,exist_ok=True)
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status":"BSD_SHARED_LOCK_BUSY","http":0}
        # Lock is held through transport+storage; other BSD collectors using
        # this same file cannot accidentally spend the reserved allowance.
        state=_quota_state(p,timezone.now())
        if state!="READY":
            return {"status":state,"http":0}
        due=choose_due(p)
        if not due:
            return {"status":"NO_MISSING_DATA","http":0}
        now=timezone.now()
        run=ProviderFetchRun.objects.create(
            provider=p,capability=due["capability"],status="running",
            scope_key=due["scope"],scope={
                "bsd_native_team_id":due["native_id"],
                "resource":due["kind"],
            },started_at=now,request_count=1,
        )
        result=None
        error_type=None
        try:
            result=BSDClient().get(due["path"],params=due["params"])
        except Exception as exc:
            error_type=type(exc).__name__
        now=timezone.now()
        status = result.status if result else None
        payload = (result.payload if result and status==200
                   and isinstance(result.payload,(list,dict)) else {})
        raw = json.dumps(payload,ensure_ascii=False,sort_keys=True).encode("utf-8")
        if len(raw)>MAX_RESPONSE_BYTES:
            payload={}
            raw=b"{}"
            error_type="response_too_large"
        semantic=("error" if error_type == "response_too_large" else
                  "success" if status==200 and payload else
                  "empty" if status==200 else
                  "forbidden" if status in (401,403) else
                  "rate_limited" if status==429 else "error")
        count = len(_rows(payload)) if due["kind"] in ("squad","players","transfers") else int(bool(payload))
        with transaction.atomic():
            run.status="success" if semantic in ("success","empty") else "failed"
            run.finished_at=now
            run.success_count=int(run.status=="success")
            run.empty_count=int(semantic=="empty")
            run.error_count=int(run.status=="failed")
            run.error=error_type or ""
            run.save(update_fields=[
                "status","finished_at","success_count","empty_count","error_count","error"
            ])
            snap=ProviderRawSnapshot.objects.create(
                provider=p,fetch_run=run,capability=due["capability"],
                phase="unknown",endpoint=due["path"],
                request_key=due["scope"],request_params=due["params"],
                external_team_id=due["native_id"],fetched_at=now,
                http_status=status,semantic_status=semantic,
                payload=payload if semantic in ("success","empty") else {},
                payload_size_bytes=len(raw),
                content_sha256=hashlib.sha256(raw).hexdigest(),
                response_headers=result.headers if result else {},
                collector_version="bsd_auxiliary_roster_form_v1",
                schema_version="bsd_v2_native",
                metadata={
                    "kind":due["kind"],"model_eligible":False,
                    "raw_received_at":now.isoformat(),
                    "source_time_known":False,"identity_auto_promoted":False,
                },
            )
            ProviderSnapshotCapability.objects.create(
                snapshot=snap,capability=due["capability"],
                semantic_status=semantic,item_count=count,
                metadata={"kind":due["kind"],"model_eligible":False},
            )
            saved=0
            if due["kind"] in ("squad","players") and semantic=="success":
                canonical_id=_verified_team(p,due["native_id"])
                if canonical_id:
                    normalized=squad_from_response(
                        payload,team_external_id=due["native_id"],captured_at=now
                    )
                    if normalized:
                        team=Team.objects.select_for_update().get(pk=canonical_id)
                        row=dict(team.raw_data or {})
                        row["bsd_current_squad"]=normalized
                        team.raw_data=row
                        team.save(update_fields=["raw_data"])
                        saved=len(normalized["players"])
        return {"status":semantic,"http":1,"kind":due["kind"],
                "snapshot_id":snap.pk,"items":count,
                "roster_players_verified":saved}


class Command(BaseCommand):
    help="Collect missing BSD v2 squad/form/coach/transfers with shared quota"

    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")

    def handle(self,*args,**options):
        self.stdout.write("BSD AUX RAW: "+repr(run_once(apply=options["apply"])))
