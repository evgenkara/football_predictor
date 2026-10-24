"""Bounded, fair PFL First/Second League postmatch ingestion + product delta.

Local collector only. Existing official identity proof and HTTP debit controls
remain authoritative; this command never enables the staged PFL provider.
Every --apply cycle handles at most two matches and exports exact-match
schema-5 deltas, including games outside the normal 12-hour Live window.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from football.models import RawMatchData
from provider_data.models import ProviderFetchRun, ProviderMatchLink, ProviderRawSnapshot
from provider_data.services.pfl_postmatch_protocol import (
    VERSION as PRINT_VERSION, verified_finished_link,
)
from provider_data.management.commands.collect_pfl_postmatch_protocols import (
    PREFIX, RETRY_HOURS, collect,
)
from provider_data.management.commands.project_pfl_postmatch_protocols import project

# Only known official PFL competitions. Unknown competition labels are
# excluded and counted instead of being guessed from country or teams.
LEAGUES = {
    "first": re.compile(
        r"(?:перша\s+ліга|первая\s+лига|first\s+league|1st\s+league|"
        r"persha\s+liha|persha\s+liga|1(?:st)?\s+division)", re.I,
    ),
    "second": re.compile(
        r"(?:друга\s+ліга|вторая\s+лига|second\s+league|2nd\s+league|"
        r"druha\s+liha|druha\s+liga|2(?:nd)?\s+division)", re.I,
    ),
}
MAX_MATCHES = 2
MAX_SPOOL = 100
MAX_CANDIDATES = 1200


def league_kind(tournament):
    country = (tournament.country_code or "").upper().strip()
    if country not in ("", "UA", "UKR"):
        return None
    title = tournament.name or ""
    matches = [slug for slug, regex in LEAGUES.items() if regex.search(title)]
    return matches[0] if len(matches) == 1 else None


def _snapshot_map(provider, native_ids):
    records = ProviderRawSnapshot.objects.filter(
        provider=provider,
        external_match_id__in=native_ids,
        collector_version=PRINT_VERSION,
        semantic_status="success",
        http_status=200,
    ).values_list("external_match_id", "endpoint")
    return set(records)


def _typed_map(match_ids):
    rows = RawMatchData.objects.filter(
        match_id__in=match_ids, provider="pfl_official",
        data_type__in=("lineups", "event"),
    ).values_list("match_id", "data_type", "data")
    result = {}
    for mid, data_type, payload in rows:
        source = (payload or {}).get("_source") if isinstance(payload, dict) else None
        if isinstance(source, dict) and source.get("provider") == "pfl_official":
            result[(mid, data_type)] = (
                source.get("snapshot_id"), source.get("source_normalizer")
            )
    return result


def select_backlog(*, now=None, limit=MAX_MATCHES, league="both", exclude_natives=None):
    """Return fair verified missing-RAW/typed links; zero provider HTTP."""
    if type(limit) is not int or not 1 <= limit <= MAX_MATCHES:
        raise ValueError("PFL max_matches must be 1..2")
    if league not in ("first", "second", "both"):
        raise ValueError("Expected first, second or both")
    now = now or timezone.now()
    links = list(ProviderMatchLink.objects.filter(
        provider__slug="pfl_official", is_safe=True,
        match__status="finished",
        match__start_timestamp__gte=now - timedelta(days=45),
        match__start_timestamp__lte=now - timedelta(hours=2),
    ).select_related(
        "provider", "match", "match__tournament",
        "match__home_team", "match__away_team",
    ).order_by("match__start_timestamp", "pk")[:MAX_CANDIDATES])
    report = {
        "links_scanned": len(links), "unknown_league": 0,
        "verified": 0, "already_typed": 0,
        "in_cooldown": 0, "first_pending": 0, "second_pending": 0,
        "unmapped_competitions": {},
    }
    by_league = {"first": [], "second": []}
    exclude_natives = set(exclude_natives or ())
    unmapped = Counter()
    if not links:
        return [], report
    snapshots = _snapshot_map(links[0].provider, [l.external_match_id for l in links])
    typed = _typed_map([l.match_id for l in links])
    cooldown_runs = set(ProviderFetchRun.objects.filter(
        provider=links[0].provider, scope_key__startswith=PREFIX,
        started_at__gte=now - timedelta(hours=RETRY_HOURS),
    ).values_list("scope_key", flat=True))
    for link in links:
        kind = league_kind(link.match.tournament)
        if kind is None:
            report["unknown_league"] += 1
            unmapped[(link.match.tournament.name or "")[:100]] += 1
            continue
        native = link.external_match_id
        if native in exclude_natives:
            continue
        page_ready = {
            part: (native, f"/game/{part}/{native}") in snapshots
            for part in ("print", "index")
        }
        lineup_ready = bool(typed.get((link.match_id, "lineups")))
        event_ready = bool(typed.get((link.match_id, "event")))
        if all(page_ready.values()) and lineup_ready and event_ready:
            report["already_typed"] += 1
            continue
        # An already-complete and typed official fixture needs no costly
        # re-validation of its provider team mappings every hourly run.
        if not verified_finished_link(link):
            continue
        report["verified"] += 1
        missing = [part for part in page_ready if not page_ready[part]]
        due = [part for part in missing
               if PREFIX + native + ":" + part not in cooldown_runs]
        if missing and not due:
            report["in_cooldown"] += 1
            continue
        by_league[kind].append(link)
        report[kind + "_pending"] += 1

    report["unmapped_competitions"] = dict(unmapped.most_common(12))
    if league != "both":
        return by_league[league][:limit], report
    # Oldest unfinished first, but give both leagues a guaranteed first slot
    # whenever each has a validated backlog. No deterministic starvation.
    chosen = []
    for kind in ("first", "second"):
        if by_league[kind] and len(chosen) < limit:
            # The same malformed official document must not permanently
            # starve every other fixture in its league. Rotate the starting
            # candidate hourly while keeping per-league fairness.
            index = now.hour % len(by_league[kind])
            chosen.append(by_league[kind].pop(index))
    rest = sorted(
        by_league["first"] + by_league["second"],
        key=lambda link: (link.match.start_timestamp, link.pk),
    )
    chosen.extend(rest[:max(0, limit - len(chosen))])
    return chosen, report


def _export_delta(match_ids, output_dir):
    from predictions.services.product_sync import (
        build_live_delta_payload, write_product_payload,
    )

    dest = Path(output_dir)
    if not dest.is_absolute():
        raise ValueError("PFL spool must be an absolute directory")
    if dest.is_symlink():
        raise ValueError("Symlink spool forbidden")
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    if len(list(dest.glob("pfl-*.json.gz"))) >= MAX_SPOOL:
        raise RuntimeError("PFL spool backpressure: unacknowledged Product Sync")
    now = timezone.now()
    payload = build_live_delta_payload(
        now=now, since=now - timedelta(minutes=1),
        explicit_match_ids=match_ids, max_matches=MAX_MATCHES,
    )
    raw = payload["sections"]["football.RawMatchData"]["rows"]
    contained = {
        row["match_id"] for row in raw
        if row["provider"] == "pfl_official"
        and row["data_type"] in ("lineups", "event")
    }
    if not set(match_ids) <= contained:
        raise RuntimeError("PFL Product Sync payload missing verified RAW rows")
    name = "pfl-" + now.strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:12]
    target = dest / (name + ".json.gz")
    write_product_payload(payload, target)
    return str(target)


def run(*, apply=False, max_matches=2, league="both", output_dir=None,
        exclude_natives=None, backfill=False):
    if apply and output_dir is None:
        raise ValueError("Applied PFL coverage requires Product Sync output_dir")
    if apply and output_dir:
        dest = Path(output_dir)
        if not dest.is_absolute() or dest.is_symlink():
            raise ValueError("PFL spool path must be absolute and not a symlink")
        dest.mkdir(mode=0o700, parents=True, exist_ok=True)
        if len(list(dest.glob("pfl-*.json.gz"))) >= MAX_SPOOL:
            raise RuntimeError("PFL spool backpressure; no extra provider HTTP")

    selected, backlog = select_backlog(
        limit=max_matches, league=league, exclude_natives=exclude_natives,
    )
    result = {
        "selected": [l.external_match_id for l in selected],
        "canonical_ids": [l.match_id for l in selected],
        "backlog": backlog, "http": 0, "saved": 0, "unchanged": 0,
        "blocked": 0, "delta_file": None,
        "mode": "APPLY" if apply else "PREVIEW",
    }
    if not selected:
        return result
    ids = [l.external_match_id for l in selected]
    before = _typed_map([l.match_id for l in selected])
    collector = collect(
        apply=apply, max_matches=max_matches, native_match_ids=ids,
        backfill=backfill,
    )
    result["http"] = collector.get("http", 0)
    result["collector"] = collector
    # No HTTP inside either offline projector. Exact source IDs prevent
    # rewriting unrelated raw/matches while accumulating coverage.
    projected = project(apply=apply, limit=len(ids), native_match_ids=ids)
    result["projection"] = projected
    result["saved"] = projected["saved"] + projected["events"]["saved"]
    result["unchanged"] = projected["unchanged"] + projected["events"]["unchanged"]
    result["blocked"] = projected["blocked"] + projected["events"]["blocked"]
    if apply:
        after = _typed_map([l.match_id for l in selected])
        changed = [l.match_id for l in selected if any(
            after.get((l.match_id, category))
            and before.get((l.match_id, category)) != after.get((l.match_id, category))
            for category in ("lineups", "event")
        )]
        if changed:
            result["delta_file"] = _export_delta(changed, output_dir)
            result["delta_matches"] = changed
    return result


class Command(BaseCommand):
    help = "Fair official PFL First+Second League RAW->XI/events->exact product delta"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--max-matches", type=int, default=2)
        parser.add_argument("--league", choices=("both", "first", "second"), default="both")
        parser.add_argument("--output-dir", default=None)

    def handle(self, *args, **options):
        try:
            summary = run(
                apply=options["apply"], max_matches=options["max_matches"],
                league=options["league"], output_dir=options["output_dir"],
            )
        except (ValueError, RuntimeError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("PFL COVERAGE: " + json.dumps(summary, ensure_ascii=False))
