"""Verified The Odds API + PropLine 1X2/totals -> SHADOW canonical odds.

No provider calls. Append-only source snapshots. Restrict to pre-kickoff
capture, uniquely mapped fixture, exact oriented team identity, complete
bookmaker markets, and valid prices. Never auto-promote to model or product.
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import Match
from predictions.models import CanonicalOddsQuote
from provider_data.models import (
    ProviderMatchLink, ProviderRawSnapshot, ProviderSnapshotProcessing,
)

VERSION="free_soccer_odds_v1"
PROVIDERS=("the_odds_api","propline")


def _norm(value):
    return " ".join(str(value or "").strip().casefold().split())


def verified_match(provider_id, row):
    eid=str(row.get("id") or "").strip()
    if not eid or len(eid)>128:
        return None
    links=list(ProviderMatchLink.objects.filter(
        provider_id=provider_id,external_match_id=eid,is_safe=True,is_verified=True
    ).select_related("match__home_team","match__away_team")[:2])
    if len(links)!=1:
        return None
    link=links[0]
    match=link.match
    kickoff=parse_datetime(str(row.get("commence_time") or ""))
    if (kickoff is None or timezone.is_naive(kickoff)
            or not link.source_kickoff
            or abs((kickoff-match.start_timestamp).total_seconds())>120
            or abs((link.source_kickoff-match.start_timestamp).total_seconds())>120
            or not _norm(row.get("home_team"))
            or not _norm(row.get("away_team"))
            or _norm(row.get("home_team"))!=_norm(match.home_team.name)
            or _norm(row.get("away_team"))!=_norm(match.away_team.name)
            or _norm(link.external_home_name)!=_norm(match.home_team.name)
            or _norm(link.external_away_name)!=_norm(match.away_team.name)):
        return None
    return match


def _price(value):
    try:
        n=Decimal(str(value))
        if n.is_finite() and Decimal("1.001")<=n<=Decimal("999.0"):
            return n.quantize(Decimal("0.0001"))
    except (InvalidOperation,TypeError,ValueError):
        pass
    return None


def _line(value):
    try:
        n=Decimal(str(value))
        if n.is_finite() and Decimal("0.5")<=n<=Decimal("20"):
            return n.quantize(Decimal("0.001"))
    except (InvalidOperation,TypeError,ValueError):
        pass
    return None


def market_quotes(row, *, match, provider, captured_at, snapshot_id):
    """All-or-nothing market per bookmaker; no partial home/away odds."""
    for book in row.get("bookmakers") or []:
        if not isinstance(book,dict):
            continue
        bookmaker=str(book.get("key") or "").strip()[:64]
        if not bookmaker:
            continue
        for market in book.get("markets") or []:
            if not isinstance(market,dict):
                continue
            if market.get("period") not in (None,""):
                continue
            key=market.get("key")
            if key not in ("h2h","totals","both_teams_to_score","btts"):
                continue
            # Soccer team totals are not the full-game total.
            if market.get("team") not in (None,""):
                continue
            source_updated_at=parse_datetime(str(market.get("last_update") or ""))
            if source_updated_at is not None and (
                timezone.is_naive(source_updated_at)
                or source_updated_at>captured_at+timedelta(minutes=2)
            ):
                continue
            items={}
            common_line=None
            invalid=False
            for outcome in market.get("outcomes") or []:
                if not isinstance(outcome,dict):
                    invalid=True;break
                name=_norm(outcome.get("name"))
                if key=="h2h":
                    if name==_norm(row.get("home_team")):
                        choice="HOME"
                    elif name==_norm(row.get("away_team")):
                        choice="AWAY"
                    elif name in ("draw","tie"):
                        choice="DRAW"
                    else:
                        invalid=True;break
                    point=None
                elif key in ("both_teams_to_score","btts"):
                    if name not in ("yes","no"):
                        invalid=True;break
                    choice=name.upper()
                    point=None
                else:
                    if name not in ("over","under"):
                        invalid=True;break
                    choice=name.upper()
                    point=_line(outcome.get("point"))
                    if point is None:
                        invalid=True;break
                    if common_line is None:
                        common_line=point
                    if common_line!=point:
                        invalid=True;break
                odd=_price(outcome.get("price"))
                if odd is None or choice in items:
                    invalid=True;break
                items[choice]=odd
            required=({"HOME","DRAW","AWAY"} if key=="h2h"
                      else {"YES","NO"} if key in ("both_teams_to_score","btts")
                      else {"OVER","UNDER"})
            if invalid or set(items)!=required:
                continue
            family=("RESULT_1X2" if key=="h2h"
                    else "BTTS" if key in ("both_teams_to_score","btts")
                    else "TOTALS")
            for choice,odd in sorted(items.items()):
                yield CanonicalOddsQuote(
                    match=match,provider=provider,bookmaker=bookmaker,
                    snapshot_label="FREE_SHADOW",period="FULL_TIME",
                    market_family=family,team_scope="NONE",
                    line=common_line if key=="totals" else None,
                    selection=choice,decimal_odds=odd,
                    source_market_id=(f"{bookmaker}:{key}:"
                                      f"{str(common_line or '')}")[:128],
                    source_updated_at=source_updated_at,
                    captured_at=captured_at,
                    normalizer_version=VERSION,
                    source_snapshot_key=f"{provider}:{snapshot_id}",
                    source_event_id=str(row["id"]),
                    source_provenance={
                        "verified_identity":"two_independent_providers_exact_120s",
                        "model_eligible":False,
                        "product_eligible":False,
                        "prematch":True,
                        "snapshot_id":snapshot_id,
                        "source_market_key":key,
                    },
                )


def run_once(*,apply=False,limit=30,now=None):
    if not 1<=limit<=200:
        raise ValueError("limit must be 1..200")
    now=now or timezone.now()
    qs=(ProviderRawSnapshot.objects.filter(
        provider__slug__in=PROVIDERS,capability="odds",
        semantic_status="success",fetched_at__lte=now,
    ).exclude(
        processing__metadata__free_soccer_odds_version=VERSION
    ).select_related("provider").order_by("-fetched_at","-pk")[:limit])
    counts=Counter()
    for snap in qs:
        payload=snap.payload
        rows=(payload if isinstance(payload,list) else
              payload.get("data",payload.get("events",[]))
              if isinstance(payload,dict) else [])
        if not isinstance(rows,list):
            counts["bad_payload"]+=1
            continue
        raw_quotes=[]
        links=0
        for row in rows:
            if not isinstance(row,dict):
                continue
            match=verified_match(snap.provider_id,row)
            if match is None:
                counts["unverified"]+=1
                continue
            links+=1
            if not snap.fetched_at<match.start_timestamp:
                counts["not_prematch"]+=1
                continue
            raw_quotes.extend(market_quotes(
                row,match=match,provider=snap.provider.slug,
                captured_at=snap.fetched_at,snapshot_id=snap.pk,
            ))
        # One source snapshot may contain repeated book/market blocks.
        # Keep first complete definition and never create duplicate DB keys.
        unique={}
        for quote in raw_quotes:
            k=(quote.match_id,quote.bookmaker,quote.period,
               quote.market_family,str(quote.line),quote.selection)
            unique.setdefault(k,quote)
        raw_quotes=list(unique.values())
        counts["snapshots"]+=1
        counts["quotes_ready"]+=len(raw_quotes)
        if not apply:
            continue
        with transaction.atomic():
            progress,_=ProviderSnapshotProcessing.objects.select_for_update().get_or_create(
                snapshot=snap,
            )
            if (progress.metadata or {}).get("free_soccer_odds_version")==VERSION:
                continue
            source_key=f"{snap.provider.slug}:{snap.pk}"
            if CanonicalOddsQuote.objects.filter(
                source_snapshot_key=source_key
            ).exists():
                counts["already_materialized"]+=1
            else:
                CanonicalOddsQuote.objects.bulk_create(raw_quotes,batch_size=400)
                counts["quotes_inserted"]+=len(raw_quotes)
            # Do not mark an unresolved snapshot complete. It may acquire
            # a verified identity later without another network request.
            if links or not rows:
                progress.metadata={
                    **(progress.metadata or {}),
                    "free_soccer_odds_version":VERSION,
                    "quote_count":len(raw_quotes),
                    "model_eligible":False,
                }
                progress.processed_at=now
                progress.save(update_fields=["metadata","processed_at"])
    counts["http"]=0
    counts["model_promotions"]=0
    return dict(counts)


class Command(BaseCommand):
    help="Materialize verified free-provider markets as causal shadow odds, zero HTTP."

    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--limit",type=int,default=30)

    def handle(self,*args,**opts):
        result=run_once(apply=opts["apply"],limit=opts["limit"])
        self.stdout.write("FREE ODDS CANONICAL: "+repr(result))
