"""Immutable BETON/Altenar RAW -> normalized research snapshots -> shadow odds.

Does not send HTTP. Reuses existing parser and immutable captures. Source event
matches are accepted only on exact, uniquely oriented team names and a strict
kickoff bound. Never changes canonical matches or promotes a model automatically.
All unknown markets/selections remain in the normalized JSONL sidecar.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import tempfile
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from data_collector.beton_altenar.longitudinal import load_snapshot
from data_collector.beton_altenar.matcher import (
    BetonFixtureMatcher, FixtureCandidate, MatchClassification,
)
from data_collector.beton_altenar.parser import BetonAltenarParser
from football.models import Match
from predictions.models import CanonicalOddsQuote

NORMALIZER_VERSION = "beton_full_markets_v1"
SHADOW_LABEL = "BETON_SHADOW"
PROVIDER = "beton_altenar"
MARKETS = {
    "1X2": "RESULT_1X2",
    "TOTAL": "TOTALS",
    "BTTS": "BTTS",
    "DOUBLE_CHANCE": "DOUBLE_CHANCE",
}
SELECTIONS = {
    "HOME": "HOME", "DRAW": "DRAW", "AWAY": "AWAY",
    "OVER": "OVER", "UNDER": "UNDER",
    "YES": "YES", "NO": "NO",
    "1X": "HOME_DRAW", "X2": "DRAW_AWAY", "12": "HOME_AWAY",
}
REQUIRED = {
    "RESULT_1X2": {"HOME", "DRAW", "AWAY"},
    "TOTALS": {"OVER", "UNDER"},
    "BTTS": {"YES", "NO"},
    "DOUBLE_CHANCE": {"HOME_DRAW", "DRAW_AWAY", "HOME_AWAY"},
}
MAX_SNAPSHOT_BYTES = 25_000_000


def _safe_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def shadow_quotes(event, fixture_id, *, captured_at, key):
    """Preserve only complete, non-suspended prematch market observations."""
    if event.kickoff is None or captured_at >= event.kickoff:
        return []
    result = []
    for market in event.markets:
        family = MARKETS.get(market.market_type)
        if family is None:
            continue
        line = market.line if family == "TOTALS" else None
        if family == "TOTALS" and line is None:
            continue
        mapping = {}
        for selection in market.selections:
            choice = SELECTIONS.get(selection.selection)
            if choice is None or not selection.usable:
                continue
            if selection.decimal_price is None or selection.decimal_price <= Decimal("1"):
                continue
            if choice in mapping:
                # Conflicting duplicate selections must not become canonical.
                mapping = {}
                break
            mapping[choice] = selection
        if not REQUIRED[family].issubset(mapping):
            continue
        for choice in sorted(REQUIRED[family]):
            selection = mapping[choice]
            result.append(CanonicalOddsQuote(
                match_id=fixture_id, provider=PROVIDER,
                bookmaker="beton_altenar",
                snapshot_label=SHADOW_LABEL,
                period="FULL_TIME", market_family=family,
                team_scope="NONE", line=line, selection=choice,
                decimal_odds=selection.decimal_price,
                source_market_id=market.source_market_id,
                source_updated_at=None,
                captured_at=captured_at,
                normalizer_version=NORMALIZER_VERSION,
                source_snapshot_key=key,
                source_event_id=event.source_event_id,
                source_provenance={
                    "mode": "SHADOW_ONLY",
                    "model_eligible": False,
                    "identity": "unique_exact_names_5m",
                    "team_order_verified": True,
                    "source_odd_id": selection.source_odd_id,
                    "source_market_id": market.source_market_id,
                    "snapshot_key": key,
                },
            ))
    return result


def _fixture_candidates(snapshot):
    # Time window covers previous/day-of/next-day fixtures. The exact matcher
    # subsequently enforces <= 5 minutes and order.
    lower = snapshot.captured_at - timedelta(days=1)
    upper = snapshot.captured_at + timedelta(days=3)
    records = Match.objects.filter(
        start_timestamp__gte=lower,
        start_timestamp__lte=upper,
    ).select_related("home_team", "away_team", "tournament")
    return [
        FixtureCandidate(
            match_id=m.pk, api_football_fixture_id=str(m.pk),
            kickoff=m.start_timestamp,
            home_name=m.home_team.name, away_name=m.away_team.name,
            league_name=m.tournament.name,
            tournament_id=m.tournament_id,
        )
        for m in records.iterator(chunk_size=300)
    ]


def prepare(snapshot, fixtures):
    """Pure normalization: nothing is lost even if identity is unresolved."""
    parsed = BetonAltenarParser().normalize_response(snapshot.payload)
    matcher = BetonFixtureMatcher()
    matched = {}
    unresolved = Counter()
    normalized = []
    used_fixture_ids = set()
    for event in parsed.events:
        resolution = matcher.match(event, fixtures)
        match = None
        if (resolution.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
                and resolution.fixture is not None
                and len(resolution.candidates) == 1
                and resolution.candidates[0].exact_names
                and resolution.candidates[0].kickoff_delta_seconds <= 300
                and event.team_order_verified):
            target = resolution.fixture.match_id
            if target not in used_fixture_ids:
                used_fixture_ids.add(target)
                match = target
                matched[event.source_event_id] = match
            else:
                unresolved["duplicate_fixture"] += 1
        if match is None:
            unresolved[resolution.classification.value] += 1
        normalized.append({
            "event_id": event.source_event_id,
            "source_ext_id": event.source_ext_id,
            "kickoff": event.kickoff.isoformat() if event.kickoff else None,
            "captured_at": snapshot.captured_at.isoformat(),
            "source_home": event.home_name,
            "source_away": event.away_name,
            "team_order_verified": event.team_order_verified,
            "source_competitors": list(event.raw_competitor_ids),
            "source_champ_id": event.source_champ_id,
            "source_category_id": event.source_category_id,
            "canonical_match_id": match,
            "resolution": "UNIQUE_EXACT_5M" if match else "UNRESOLVED",
            "markets": [{
                "source_market_id": market.source_market_id,
                "source_type_id": market.source_type_id,
                "market_type": market.market_type,
                "line": str(market.line) if market.line is not None else None,
                "variant": market.variant,
                "selections": [{
                    "source_odd_id": sel.source_odd_id,
                    "selection": sel.selection,
                    "price": str(sel.decimal_price) if sel.decimal_price is not None else None,
                    "odd_status": sel.odd_status,
                    "source_competitor_id": sel.source_competitor_id,
                    "usable": sel.usable,
                } for sel in market.selections],
            } for market in event.markets],
        })
    quotes = []
    for event in parsed.events:
        match = matched.get(event.source_event_id)
        if match:
            quotes.extend(shadow_quotes(
                event, match, captured_at=snapshot.captured_at,
                key=snapshot.payload_path.stem,
            ))
    return normalized, quotes, unresolved, parsed.diagnostics


def _write_sidecar(directory, snapshot, normalized, stats):
    directory.mkdir(parents=True, exist_ok=True)
    key = snapshot.payload_path.stem
    final = directory / f"{key}.jsonl"
    if final.exists():
        # Existing fully-normalized snapshots never get silently overwritten.
        return final, False
    header = {"type": "snapshot", "version": NORMALIZER_VERSION,
              "sha256": snapshot.sha256,
              "captured_at": snapshot.captured_at.isoformat(),
              "source": PROVIDER, "scope": snapshot.scope,
              "shadow_only": True, "counters": dict(stats)}
    lines = [_safe_json(header)]
    lines += [_safe_json({"type": "event", **row}) for row in normalized]
    raw = ("\n".join(lines) + "\n").encode("utf-8")
    if len(raw) > MAX_SNAPSHOT_BYTES:
        raise ValueError("Normalized BETON snapshot over bounded write size")
    fd, temp = tempfile.mkstemp(dir=directory, prefix=".beton.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        # link() is atomic and fails rather than replacing immutable evidence.
        os.link(temp, final)
    finally:
        Path(temp).unlink(missing_ok=True)
    return final, True


class Command(BaseCommand):
    help = "Normalize BETON immutable files; optionally persist strict-match research-only odds."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=2)
        parser.add_argument("--history-root", default="cache/beton_altenar/history")
        parser.add_argument("--normalized-root", default="cache/beton_altenar/normalized")
        parser.add_argument("--lock-file", default=None,
                            help="Optional shared lock when normalizing from a detached worktree")

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 20:
            raise CommandError("--limit must be 1..20")
        root = Path(options["history_root"])
        target = Path(options["normalized_root"])
        if not root.is_absolute():
            root = Path(settings.BASE_DIR) / root
        if not target.is_absolute():
            target = Path(settings.BASE_DIR) / target
        if not root.exists():
            self.stdout.write("BETON NORMALIZE: NO_ARCHIVED_RAW")
            return
        import datetime
        files = sorted(root.rglob("*.meta.json"), reverse=True)
        pending = [x for x in files if not (target / (x.name.removesuffix(".meta.json") + ".jsonl")).exists()]
        if not pending:
            self.stdout.write("BETON NORMALIZE: ALL_ARCHIVES_ALREADY_NORMALIZED")
            return
        lock_file = (Path(options["lock_file"]) if options["lock_file"]
                     else Path(settings.BASE_DIR) / "logs/beton_normalize.lock")
        lock_file.parent.mkdir(exist_ok=True, parents=True)
        with lock_file.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.stdout.write("BETON NORMALIZE: busy")
                return
            stats = Counter()
            for path in pending[:limit]:
                stats["processed"] += 1
                try:
                    snapshot = load_snapshot(path)  # Verifies immutable SHA.
                    fixtures = _fixture_candidates(snapshot)
                    normalized, quotes, unresolved, diagnostics = prepare(snapshot, fixtures)
                    stats["events"] += len(normalized)
                    stats["matched"] += sum(row["canonical_match_id"] is not None
                                            for row in normalized)
                    stats["quotes_selected"] += len(quotes)
                    stats["markets"] += sum(len(row["markets"]) for row in normalized)
                    stats["selections"] += sum(len(m["selections"])
                        for row in normalized for m in row["markets"])
                    if options["apply"]:
                        # Shadow quotes are written before publishing sidecar:
                        # a failure does not make partially consumed RAW "done".
                        with transaction.atomic():
                            CanonicalOddsQuote.objects.bulk_create(
                                quotes, ignore_conflicts=True, batch_size=350
                            )
                        _, created = _write_sidecar(target, snapshot, normalized, stats)
                        stats["archive_created"] += int(created)
                except Exception as exc:
                    stats["errors"] += 1
                    self.stderr.write(
                        f"BETON NORMALIZE: skipped {path.name} "
                        f"({type(exc).__name__})"
                    )
            self.stdout.write(
                "BETON NORMALIZE: mode=%s HTTP=0 %s" %
                ("APPLY" if options["apply"] else "PREVIEW", dict(stats))
            )
