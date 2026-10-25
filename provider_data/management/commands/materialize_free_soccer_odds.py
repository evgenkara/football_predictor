"""Verified free-source odds -> replayable SHADOW canonical odds.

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
from django.db.models import F, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import Match
from predictions.models import CanonicalOddsQuote
from predictions.services.model_arena.market_first_price_formats_v1 import (
    normalized_odds, complete_bookmaker_margin,
)
from provider_data.models import (
    ProviderMatchLink, ProviderRawSnapshot, ProviderSnapshotProcessing,
)

VERSION="free_soccer_odds_v2"
PROVIDERS=("the_odds_api","propline")


def _norm(value):
    return " ".join(str(value or "").strip().casefold().split())


def cached_verified_links(provider_id, rows):
    """One bounded indexed lookup per chunk, not one DB query per odds event.

    Store at most two matches per native ID: a second match makes identity
    ambiguous and must remain blocked. The original strict verified_match
    proof, including kickoff and oriented home/away team names, is unchanged.
    """
    ids = sorted({
        native for row in rows if isinstance(row, dict)
        for native in [str(row.get("id") or "").strip()]
        if native and len(native) <= 128
    })
    result = {native: [] for native in ids}
    for start in range(0, len(ids), 400):
        matches = ProviderMatchLink.objects.filter(
            provider_id=provider_id,
            external_match_id__in=ids[start:start + 400],
            is_safe=True, is_verified=True,
        ).select_related("match__home_team", "match__away_team")
        for link in matches.iterator(chunk_size=200):
            found = result[link.external_match_id]
            if len(found) < 2:
                found.append(link)
    return result


def verified_match(provider_id, row, *, cached_links=None):
    eid=str(row.get("id") or "").strip()
    if not eid or len(eid)>128:
        return None
    if cached_links is None:
        links=list(ProviderMatchLink.objects.filter(
            provider_id=provider_id,external_match_id=eid,is_safe=True,is_verified=True
        ).select_related("match__home_team","match__away_team")[:2])
    else:
        links=cached_links.get(eid, [])
    if len(links)!=1:
        return None
    link=links[0]
    # A generic/manual is_verified flag is not proof that the two free
    # provider feeds independently corroborated this fixture. Provenance
    # must describe the actual accepted verification method.
    if (link.evidence or {}).get("verified_rule") != (
        "free_soccer_two_independent_sources_exact_fixture_v1"
    ):
        return None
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
                odd=normalized_odds(provider, outcome)
                if odd is None or choice in items:
                    invalid=True;break
                items[choice]=odd
            required=({"HOME","DRAW","AWAY"} if key=="h2h"
                      else {"YES","NO"} if key in ("both_teams_to_score","btts")
                      else {"OVER","UNDER"})
            if (invalid or set(items)!=required
                    or not complete_bookmaker_margin(items.values())):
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
                        "odds_price_semantics": (
                            "DECIMAL_PROPLINE_AMERICAN_V1"
                            if provider == "propline" else "DECIMAL_ODDS_API_V1"
                        ),
                    },
                )


def _quote_key(quote):
    """Same identity dimensions as the CanonicalOddsQuote source constraints."""
    return (
        quote.match_id, quote.bookmaker, quote.period, quote.market_family,
        quote.team_scope, quote.line, quote.selection,
    )


def run_once(*, apply=False, limit=30, now=None, provider_slug=None):
    """Replay RAW until every native event is resolved; never re-fetch provider.

    A feed snapshot can contain hundreds of events. Marking it complete after
    the FIRST verified event permanently loses later verified fixtures.
    Rotate still-unresolved snapshots using persisted per-version check times
    so one busy league cannot starve the archive.
    """
    if not 1 <= limit <= 200:
        raise ValueError("limit must be 1..200")
    if provider_slug is not None and provider_slug not in PROVIDERS:
        raise ValueError("Unsupported source-specific free-odds lane")
    now = now or timezone.now()
    eligible_providers = (provider_slug,) if provider_slug is not None else PROVIDERS
    qs = (ProviderRawSnapshot.objects.filter(
        provider__slug__in=eligible_providers,
        capability="odds", semantic_status="success", fetched_at__lte=now,
    ).filter(
        # JSON paths absent in ProviderSnapshotProcessing are SQL NULL.
        # A plain .exclude(key=VERSION) drops pending snapshots too:
        # NOT (NULL = VERSION) is UNKNOWN, not TRUE in PostgreSQL.
        Q(processing__isnull=True)
        | Q(processing__metadata__free_soccer_odds_version__isnull=True)
        | ~Q(processing__metadata__free_soccer_odds_version=VERSION),
    ).select_related("provider").order_by(
        F("processing__metadata__free_soccer_odds_checked_v2").asc(
            nulls_first=True,
        ),
        "-fetched_at", "-pk",
    )[:limit])
    counts = Counter()
    for snap in qs:
        payload = snap.payload
        rows = (payload if isinstance(payload, list) else
                payload.get("data", payload.get("events", []))
                if isinstance(payload, dict) else [])
        if not isinstance(rows, list):
            counts["bad_payload"] += 1
            # Immutable RAW cannot become a list later; quarantine once
            # rather than permanently blocking the replay queue.
            if apply:
                with transaction.atomic():
                    progress, _ = (ProviderSnapshotProcessing.objects
                        .select_for_update().get_or_create(snapshot=snap))
                    meta = dict(progress.metadata or {})
                    meta.update({
                        "free_soccer_odds_version": VERSION,
                        "free_soccer_odds_checked_v2": now.isoformat(),
                        "free_soccer_odds_invalid_shape_v2": True,
                        "model_eligible": False,
                    })
                    progress.metadata = meta
                    progress.processed_at = now
                    progress.save(update_fields=["metadata", "processed_at"])
            continue
        native_links = cached_verified_links(snap.provider_id, rows)
        raw_quotes = []
        unresolved = 0
        invalid_rows = 0
        matched = 0
        for row in rows:
            if not isinstance(row, dict):
                invalid_rows += 1
                continue
            match = verified_match(
                snap.provider_id, row, cached_links=native_links,
            )
            if match is None:
                unresolved += 1
                counts["unverified"] += 1
                continue
            matched += 1
            if not snap.fetched_at < match.start_timestamp:
                counts["not_prematch"] += 1
                continue
            raw_quotes.extend(market_quotes(
                row, match=match, provider=snap.provider.slug,
                captured_at=snap.fetched_at, snapshot_id=snap.pk,
            ))
        unique = {}
        for quote in raw_quotes:
            unique.setdefault(_quote_key(quote), quote)
        raw_quotes = list(unique.values())
        counts["snapshots"] += 1
        counts["matched_events"] += matched
        counts["unresolved_events"] += unresolved
        counts["invalid_event_rows"] += invalid_rows
        counts["quotes_ready"] += len(raw_quotes)
        if not apply:
            continue
        with transaction.atomic():
            progress, _ = (ProviderSnapshotProcessing.objects
                .select_for_update().get_or_create(snapshot=snap))
            if (progress.metadata or {}).get("free_soccer_odds_version") == VERSION:
                continue
            source_key = f"{snap.provider.slug}:{snap.pk}"
            existing_qs = CanonicalOddsQuote.objects.filter(
                provider=snap.provider.slug, source_snapshot_key=source_key,
            )
            old_keys = set(existing_qs.values_list(
                "match_id", "bookmaker", "period", "market_family",
                "team_scope", "line", "selection",
            ))
            fresh = [q for q in raw_quotes if _quote_key(q) not in old_keys]
            if fresh:
                # Database uniqueness guards concurrent invocations. Never
                # overwrite previously captured odds or source provenance.
                CanonicalOddsQuote.objects.bulk_create(
                    fresh, batch_size=400, ignore_conflicts=True,
                )
                counts["quotes_inserted"] += existing_qs.count() - len(old_keys)
            elif raw_quotes:
                counts["already_materialized"] += 1
            meta = dict(progress.metadata or {})
            meta.update({
                "free_soccer_odds_checked_v2": now.isoformat(),
                "free_soccer_odds_pending_events_v2": unresolved,
                "free_soccer_odds_quote_count_v2": len(raw_quotes),
                "model_eligible": False,
            })
            # Only certify a full snapshot when *all* its native events
            # have verified or permanently non-prematch dispositions.
            if unresolved == 0:
                meta["free_soccer_odds_version"] = VERSION
                counts["fully_processed"] += 1
            else:
                meta.pop("free_soccer_odds_version", None)
                counts["pending_snapshots"] += 1
            progress.metadata = meta
            progress.processed_at = now
            progress.save(update_fields=["metadata", "processed_at"])
    counts["http"] = 0
    counts["model_promotions"] = 0
    return dict(counts)


class Command(BaseCommand):
    help="Materialize verified free-provider markets as causal shadow odds, zero HTTP."

    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--limit",type=int,default=30)
        parser.add_argument("--provider",choices=PROVIDERS,
                            help="M2: independently scheduled free-odds lane")

    def handle(self,*args,**opts):
        result=run_once(apply=opts["apply"],limit=opts["limit"],
                        provider_slug=opts["provider"])
        self.stdout.write("FREE ODDS CANONICAL: "+repr(result))
