"""Validate OddsPapi bookmaker depth on API-Football T24 coverage gaps."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import unicodedata

from collections import Counter, defaultdict
from datetime import date as date_type, datetime, time as datetime_time, timedelta
from pathlib import Path
from statistics import mean
from zoneinfo import ZoneInfo

import requests
from rapidfuzz import fuzz

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from football.models import Match
from predictions.models import ApiFootballOddsSnapshot


BASE_URL = "https://api.oddspapi.io/v4"
MAX_TOURNAMENTS_PER_REQUEST = 5
MATCH_TIME_TOLERANCE_SECONDS = 600
RATE_LIMIT_SAFETY_SECONDS = 0.25
MAX_RATE_LIMIT_RETRIES = 5
MATCHER_PROFILE = "oddspapi_match_v1_legacy"
LEGACY_CANDIDATE_DELTA_MINUTES = 20
LEGACY_TRUSTED_DELTA_MINUTES = 5
LEGACY_MIN_AVG = 88
LEGACY_MIN_WEAK = 82
LEGACY_MIN_MARGIN = 7

NOISE = {
    "fc", "cf", "sc", "afc", "ac", "fk", "nk", "cd", "ud", "sd",
    "ad", "ca", "rc", "as", "asd", "tj", "sk", "tsv", "sv", "sg",
    "if", "us", "ec", "cp",
}
WOMEN_ALIASES = {
    "wfc", "women", "woman", "ladies", "femenino", "femenina", "femenil",
    "femminile", "feminine",
}


def parse_datetime(value):
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def normalize_legacy_team_name(value):
    """Normalize a team name exactly as oddspapi_match_v1_legacy did."""
    value = (
        unicodedata.normalize("NFKD", value or "")
        .encode("ascii", "ignore")
        .decode("ascii")
        .lower()
    )
    women_pattern = r"\b(?:" + "|".join(sorted(WOMEN_ALIASES)) + r")\b"
    value = re.sub(women_pattern, " w ", value)
    value = re.sub(r"\bu[\s_-]?(\d{1,2})\b", r" u\1 ", value)
    value = re.sub(r"\b(?:reserves|reserve|ii)\b", " 2 ", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    tokens = [token for token in value.split() if token not in NOISE]
    if len(tokens) > 1:
        tokens = ["2" if token == "b" else token for token in tokens]
    return " ".join(tokens)


def legacy_structure(name):
    tokens = set(name.split())
    return {
        "women": "w" in tokens,
        "age_groups": frozenset(
            token for token in tokens if re.fullmatch(r"u\d{1,2}", token)
        ),
    }


def legacy_structure_compatible(left, right):
    left_structure = legacy_structure(left)
    right_structure = legacy_structure(right)
    return (
        left_structure["women"] == right_structure["women"]
        and left_structure["age_groups"] == right_structure["age_groups"]
    )


def legacy_team_similarity(left, right):
    return max(fuzz.WRatio(left, right), fuzz.token_set_ratio(left, right))


def match_oddspapi_v1_legacy(local_matches, fixtures):
    """Return historical trusted matches plus deterministic matcher diagnostics."""
    normalized_matches = [
        (
            match,
            normalize_legacy_team_name(match.home_team.name),
            normalize_legacy_team_name(match.away_team.name),
        )
        for match in local_matches
    ]
    fixture_by_id = {}
    match_by_id = {match.pk: match for match in local_matches}
    proposals = []
    audit = {
        "matcher_profile": MATCHER_PROFILE,
        "fixture_board_rows": len(fixtures),
        "local_universe_count": len(local_matches),
        "pairs_within_20_minutes": 0,
        "structural_rejections": 0,
        "structural_rejections_by_reason": {"women": 0, "age_group": 0},
        "candidate_count": 0,
        "fixtures_without_candidates": 0,
        "threshold_rejections": {
            "delta": 0,
            "avg": 0,
            "weak": 0,
            "margin": 0,
        },
        "normalization_outputs": {
            "local": [
                {
                    "match_id": match.pk,
                    "home_raw": match.home_team.name,
                    "home_normalized": home,
                    "away_raw": match.away_team.name,
                    "away_normalized": away,
                }
                for match, home, away in normalized_matches
            ],
            "fixtures": [],
        },
        "one_to_one_conflicts": [],
    }

    for fixture in fixtures:
        fixture_id = str(fixture.get("fixtureId") or "")
        fixture_time = parse_datetime(fixture.get("startTime"))
        if not fixture_id or fixture_time is None:
            audit["fixtures_without_candidates"] += 1
            continue
        fixture_by_id[fixture_id] = fixture
        fixture_home = normalize_legacy_team_name(fixture.get("participant1Name"))
        fixture_away = normalize_legacy_team_name(fixture.get("participant2Name"))
        audit["normalization_outputs"]["fixtures"].append({
            "fixture_id": fixture_id,
            "home_raw": fixture.get("participant1Name"),
            "home_normalized": fixture_home,
            "away_raw": fixture.get("participant2Name"),
            "away_normalized": fixture_away,
        })
        candidates = []
        for match, local_home, local_away in normalized_matches:
            delta_minutes = abs(
                (fixture_time - match.start_timestamp).total_seconds()
            ) / 60.0
            if delta_minutes > LEGACY_CANDIDATE_DELTA_MINUTES:
                continue
            audit["pairs_within_20_minutes"] += 1
            home_local_structure = legacy_structure(local_home)
            home_fixture_structure = legacy_structure(fixture_home)
            away_local_structure = legacy_structure(local_away)
            away_fixture_structure = legacy_structure(fixture_away)
            women_compatible = (
                home_local_structure["women"] == home_fixture_structure["women"]
                and away_local_structure["women"] == away_fixture_structure["women"]
            )
            age_compatible = (
                home_local_structure["age_groups"] == home_fixture_structure["age_groups"]
                and away_local_structure["age_groups"] == away_fixture_structure["age_groups"]
            )
            if not women_compatible or not age_compatible:
                audit["structural_rejections"] += 1
                if not women_compatible:
                    audit["structural_rejections_by_reason"]["women"] += 1
                if not age_compatible:
                    audit["structural_rejections_by_reason"]["age_group"] += 1
                continue
            home_score = legacy_team_similarity(local_home, fixture_home)
            away_score = legacy_team_similarity(local_away, fixture_away)
            average = (home_score + away_score) / 2.0
            weak = min(home_score, away_score)
            combined = average - min(delta_minutes * 0.05, 1.0)
            candidates.append({
                "combined": combined,
                "delta_minutes": delta_minutes,
                "avg": average,
                "weak": weak,
                "match_id": match.pk,
            })
            audit["candidate_count"] += 1
        candidates.sort(key=lambda row: row["combined"], reverse=True)
        if not candidates:
            audit["fixtures_without_candidates"] += 1
            continue
        best = candidates[0]
        second_combined = candidates[1]["combined"] if len(candidates) > 1 else 0
        margin = best["combined"] - second_combined
        gates = {
            "delta": best["delta_minutes"] <= LEGACY_TRUSTED_DELTA_MINUTES,
            "avg": best["avg"] >= LEGACY_MIN_AVG,
            "weak": best["weak"] >= LEGACY_MIN_WEAK,
            "margin": margin >= LEGACY_MIN_MARGIN,
        }
        for gate, passed in gates.items():
            if not passed:
                audit["threshold_rejections"][gate] += 1
        if not all(gates.values()):
            continue
        proposals.append((best["combined"], margin, best["match_id"], fixture_id))

    proposals.sort(reverse=True)
    used_matches = set()
    used_fixtures = set()
    accepted = []
    duplicate_match_conflicts = 0
    duplicate_fixture_conflicts = 0
    for proposal in proposals:
        _combined, _margin, match_id, fixture_id = proposal
        if match_id in used_matches:
            duplicate_match_conflicts += 1
            audit["one_to_one_conflicts"].append({
                "reason": "duplicate_match", "match_id": match_id,
                "fixture_id": fixture_id,
            })
            continue
        if fixture_id in used_fixtures:
            duplicate_fixture_conflicts += 1
            audit["one_to_one_conflicts"].append({
                "reason": "duplicate_fixture", "match_id": match_id,
                "fixture_id": fixture_id,
            })
            continue
        used_matches.add(match_id)
        used_fixtures.add(fixture_id)
        accepted.append((match_by_id[match_id], fixture_by_id[fixture_id]))

    audit.update({
        "proposal_count": len(proposals),
        "trusted_before_one_to_one_count": len(proposals),
        "duplicate_match_conflicts": duplicate_match_conflicts,
        "duplicate_fixture_conflicts": duplicate_fixture_conflicts,
        "final_accepted_count": len(accepted),
        "accepted_match_ids": sorted(used_matches),
        "accepted_fixture_ids": sorted(used_fixtures),
        "accepted_pairs": [
            {"match_id": match.pk, "fixture_id": str(fixture["fixtureId"])}
            for match, fixture in accepted
        ],
    })
    return accepted, audit


def extract_fixtures(payload):
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    for key in ("fixtures", "events", "data"):
        value = payload.get(key)
        if isinstance(value, list):
            return value
    return [payload] if payload.get("fixtureId") else []


def chunked(values, size):
    if not 1 <= size <= MAX_TOURNAMENTS_PER_REQUEST:
        raise ValueError("Tournament request size must be between 1 and 5")
    return [values[index:index + size] for index in range(0, len(values), size)]


def load_market_dictionary(path):
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CommandError(f"Cannot read OddsPapi market dictionary: {path}") from exc
    return {
        str(row["marketId"]): row
        for row in rows
        if row.get("sportId") == 10 and row.get("marketId") is not None
    }


def classify_market(definition):
    """Return the canonical validation family for an OddsPapi definition."""
    if not definition or definition.get("period") != "fulltime":
        return None
    market_type = str(definition.get("marketType") or "").lower()
    market_name = str(definition.get("marketName") or "").lower()
    if market_type == "teamtotals-team1" or market_name == "over under team 1":
        return "HOME_TEAM_TOTAL"
    if market_type == "teamtotals-team2" or market_name == "over under team 2":
        return "AWAY_TEAM_TOTAL"
    if market_type == "1x2":
        return "1X2"
    if market_type == "bothteamsscore":
        return "BTTS"
    if market_type == "doublechance":
        return "DOUBLE_CHANCE"
    if market_type == "totals":
        return "TOTALS"
    if market_type == "spreads" and "handicap" in market_name:
        return "ASIAN_HANDICAP"
    return None


def retry_delay_seconds(payload):
    candidates = [payload]
    if isinstance(payload, dict):
        candidates.extend(payload.get(key) for key in ("error", "meta", "rateLimit"))
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        for key in ("retryMs", "retry_ms"):
            try:
                return max(0.0, float(candidate[key]) / 1000.0) + RATE_LIMIT_SAFETY_SECONDS
            except (KeyError, TypeError, ValueError):
                pass
        for key in ("retryAfter", "retry_after"):
            try:
                return max(0.0, float(candidate[key])) + RATE_LIMIT_SAFETY_SECONDS
            except (KeyError, TypeError, ValueError):
                pass
    return 1.0 + RATE_LIMIT_SAFETY_SECONDS


class OddsPapiClient:
    def __init__(self, api_key, session=None, sleep=None):
        self.api_key = api_key
        self.session = session or requests.Session()
        self.sleep = sleep or time.sleep

    def odds_by_tournaments(self, tournament_ids, bookmaker):
        if not 1 <= len(tournament_ids) <= MAX_TOURNAMENTS_PER_REQUEST:
            raise ValueError("OddsPapi accepts at most 5 tournaments per request")
        params = {
            "apiKey": self.api_key,
            "tournamentIds": ",".join(str(value) for value in tournament_ids),
            "bookmakers": bookmaker,
            "language": "en",
            "verbosity": 3,
        }
        for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
            response = self.session.get(
                f"{BASE_URL}/odds-by-tournaments", params=params, timeout=60
            )
            try:
                payload = response.json()
            except (TypeError, ValueError):
                payload = None
            if response.status_code == 200:
                return payload
            if response.status_code == 429 and attempt < MAX_RATE_LIMIT_RETRIES:
                self.sleep(retry_delay_seconds(payload))
                continue
            # Deliberately omit response.url/request params: they contain the key.
            raise CommandError(f"OddsPapi odds request failed with HTTP {response.status_code}")
        raise CommandError("OddsPapi rate-limit retry budget exhausted")


def batch_filename(start_rank, end_rank, tournament_ids):
    ids = "-".join(str(value) for value in tournament_ids)
    return f"batch_r{start_rank:03d}-r{end_rank:03d}_t{ids}.json"


def is_successful_cache(path):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if isinstance(payload, list):
        return True
    if not isinstance(payload, dict):
        return False
    return bool(payload.get("fixtureId")) or any(
        isinstance(payload.get(key), list) for key in ("fixtures", "events", "data")
    )


def collect_batches(
    selected,
    output_dir,
    bookmaker,
    max_per_request,
    skip_existing,
    dry_run,
    client_factory,
    emit=lambda _message: None,
):
    """Load cached batches or request missing ones, returning flattened fixtures."""
    selected_ids = [row["tournament_id"] for row in selected]
    fixtures = []
    client = None
    for tournament_batch in chunked(selected_ids, max_per_request) if selected_ids else []:
        ranks = [row["rank"] for row in selected if row["tournament_id"] in tournament_batch]
        path = output_dir / batch_filename(min(ranks), max(ranks), tournament_batch)
        if skip_existing and is_successful_cache(path):
            emit(f"cache hit: {path.name}")
            fixtures.extend(extract_fixtures(json.loads(path.read_text(encoding="utf-8"))))
            continue
        if dry_run:
            emit(f"dry run: would request {','.join(tournament_batch)} -> {path.name}")
            continue
        if client is None:
            client = client_factory()
        payload = client.odds_by_tournaments(tournament_batch, bookmaker)
        write_json(path, payload)
        fixtures.extend(extract_fixtures(payload))
        emit(f"saved: {path.name}")
    return fixtures


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(serialized, encoding="utf-8")


def market_report(fixtures, target_rows, bookmaker, market_definitions):
    targets = {str(row["fixture_id"]): row for row in target_rows}
    returned = {}
    for fixture in fixtures:
        fixture_id = str(fixture.get("fixtureId") or "")
        start = parse_datetime(fixture.get("startTime"))
        target = targets.get(fixture_id)
        if not target or start is None:
            continue
        # Tournament endpoints can return adjacent dates and unrelated fixtures.
        if str(fixture.get("tournamentId")) != str(target["tournament_id"]):
            continue
        if abs((start - parse_datetime(target["start_time"])).total_seconds()) > MATCH_TIME_TOLERANCE_SECONDS:
            continue
        returned[fixture_id] = fixture

    rows = []
    totals_lines = Counter()
    for fixture_id, fixture in returned.items():
        bookmaker_data = (fixture.get("bookmakerOdds") or {}).get(bookmaker) or {}
        markets = bookmaker_data.get("markets") or {}
        families = set()
        full_time_families = set()
        lines = set()
        for market_id in markets:
            definition = market_definitions.get(str(market_id))
            family = classify_market(definition)
            if definition and definition.get("period") == "fulltime":
                full_time_families.add(
                    (definition.get("marketType"), definition.get("marketName"))
                )
            if family:
                families.add(family)
            if family == "TOTALS":
                line = definition.get("handicap")
                if line is not None:
                    lines.add(float(line))
        for line in lines:
            totals_lines[f"{line:g}"] += 1
        core = {
            "1X2", "BTTS", "DOUBLE_CHANCE", "TOTALS",
            "ASIAN_HANDICAP", "HOME_TEAM_TOTAL", "AWAY_TEAM_TOTAL",
        }
        rows.append({
            "fixture_id": fixture_id,
            "families": families,
            "market_ids": len(markets),
            "ft_families": len(full_time_families),
            "totals_lines": lines,
            "core_complete": core.issubset(families),
        })

    denominator = len(target_rows)
    def coverage(predicate):
        count = sum(bool(predicate(row)) for row in rows)
        return {"count": count, "pct": round(100 * count / denominator, 1) if denominator else 0.0}
    def distribution(field):
        values = [row[field] for row in rows]
        if not values:
            return {"avg": 0.0, "min": 0, "max": 0}
        return {"avg": round(mean(values), 2), "min": min(values), "max": max(values)}

    result = {
        "targets": denominator,
        "fixture_return": coverage(lambda row: True),
        "markets": {
            "1x2": coverage(lambda row: "1X2" in row["families"]),
            "btts": coverage(lambda row: "BTTS" in row["families"]),
            "double_chance": coverage(lambda row: "DOUBLE_CHANCE" in row["families"]),
            "any_ft_totals": coverage(lambda row: "TOTALS" in row["families"]),
            "ou_1_5": coverage(lambda row: 1.5 in row["totals_lines"]),
            "ou_2_5": coverage(lambda row: 2.5 in row["totals_lines"]),
            "ou_3_5": coverage(lambda row: 3.5 in row["totals_lines"]),
            "asian_handicap": coverage(lambda row: "ASIAN_HANDICAP" in row["families"]),
            "home_team_total": coverage(lambda row: "HOME_TEAM_TOTAL" in row["families"]),
            "away_team_total": coverage(lambda row: "AWAY_TEAM_TOTAL" in row["families"]),
            "core_complete": coverage(lambda row: row["core_complete"]),
        },
        "market_ids": distribution("market_ids"),
        "ft_market_families": distribution("ft_families"),
        "totals_line_distribution": dict(sorted(totals_lines.items(), key=lambda item: float(item[0]))),
        "diversity": {
            "countries": len({row.get("category") for row in target_rows if row.get("category")}),
            "tournaments": len({str(row["tournament_id"]) for row in target_rows}),
            "country_names": sorted({row.get("category") for row in target_rows if row.get("category")}),
            "tournament_names": sorted(
                {row.get("tournament") for row in target_rows if row.get("tournament")}
            ),
        },
    }
    return result


class Command(BaseCommand):
    help = "Validate OddsPapi coverage fallback and football market depth"

    def add_arguments(self, parser):
        parser.add_argument("--date", required=True, type=date_type.fromisoformat)
        parser.add_argument("--bookmaker", required=True)
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--start-rank", type=int, default=1)
        parser.add_argument("--end-rank", type=int)
        parser.add_argument("--skip-existing", action="store_true")
        parser.add_argument("--max-tournaments-per-request", type=int, default=5)
        parser.add_argument("--matcher-profile", choices=[MATCHER_PROFILE], default=MATCHER_PROFILE)
        parser.add_argument("--matcher-diagnostic", type=Path)

    def cache_root(self):
        return Path(settings.BASE_DIR) / "cache" / "odds_sources" / "oddspapi"

    def trusted_matches(self, local_matches, fixtures, with_audit=False):
        matches, audit = match_oddspapi_v1_legacy(local_matches, fixtures)
        return (matches, audit) if with_audit else matches

    def build_manifest(self, requested_date, bookmaker, local_matches, matched, usable_ids):
        recovered = [(match, fixture) for match, fixture in matched if match.pk not in usable_ids]
        by_tournament = defaultdict(list)
        for match, fixture in recovered:
            by_tournament[str(fixture["tournamentId"])].append((match, fixture))
        # Stable sort preserves first recovered-fixture occurrence for equal
        # counts, matching the historical audit ranking convention.
        ranked = sorted(by_tournament, key=lambda tournament_id: -len(by_tournament[tournament_id]))
        rows = []
        tournaments = []
        for rank, tournament_id in enumerate(ranked, start=1):
            group = by_tournament[tournament_id]
            sample = group[0][1]
            tournaments.append({
                "rank": rank,
                "tournament_id": tournament_id,
                "category": sample.get("categoryName"),
                "tournament": sample.get("tournamentName"),
                "target_count": len(group),
            })
            for match, fixture in sorted(group, key=lambda item: (item[0].start_timestamp, item[0].pk)):
                rows.append({
                    "local_match_id": match.pk,
                    "fixture_id": str(fixture["fixtureId"]),
                    "tournament_id": tournament_id,
                    "tournament_rank": rank,
                    "category": fixture.get("categoryName"),
                    "tournament": fixture.get("tournamentName"),
                    "start_time": fixture.get("startTime"),
                    "home": fixture.get("participant1Name"),
                    "away": fixture.get("participant2Name"),
                })
        payload = {
            "schema_version": 1,
            "date": requested_date.isoformat(),
            "bookmaker": bookmaker,
            "local_fixture_count": len(local_matches),
            "trusted_match_count": len(matched),
            "usable_api_football_t24_count": len(usable_ids),
            "recovered_count": len(recovered),
            "tournaments": tournaments,
            "targets": rows,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        payload["content_sha256"] = hashlib.sha256(canonical).hexdigest()
        return payload

    def freeze_manifest(self, path, manifest):
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise CommandError(f"Existing target manifest is invalid: {path}") from exc
            if existing != manifest:
                raise CommandError(f"Frozen target manifest differs from reconstructed targets: {path}")
            return
        write_json(path, manifest)

    def handle(self, *args, **options):
        requested_date = options["date"]
        bookmaker = options["bookmaker"].strip().lower()
        max_per_request = options["max_tournaments_per_request"]
        if not 1 <= max_per_request <= MAX_TOURNAMENTS_PER_REQUEST:
            raise CommandError("--max-tournaments-per-request must be between 1 and 5")
        if options["start_rank"] < 1:
            raise CommandError("--start-rank must be at least 1")
        if options["end_rank"] is not None and options["end_rank"] < options["start_rank"]:
            raise CommandError("--end-rank must not precede --start-rank")

        root = self.cache_root()
        board_path = root / "bookmaker_coverage" / f"{bookmaker}_{requested_date.isoformat()}.json"
        dictionary_path = root / "football_markets.json"
        try:
            board = extract_fixtures(json.loads(board_path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as exc:
            raise CommandError(f"Cannot read cached bookmaker fixture board: {board_path}") from exc
        market_definitions = load_market_dictionary(dictionary_path)

        zone = ZoneInfo(settings.TIME_ZONE)
        day_start = datetime.combine(requested_date, datetime_time.min, tzinfo=zone)
        day_end = day_start + timedelta(days=1)
        local_matches = list(
            Match.objects.filter(start_timestamp__gte=day_start, start_timestamp__lt=day_end)
            .select_related("home_team", "away_team", "tournament")
            .order_by("start_timestamp", "pk")
        )
        usable_ids = set(
            ApiFootballOddsSnapshot.objects.filter(
                match__in=local_matches, snapshot_label="T24", available=True
            ).values_list("match_id", flat=True).distinct()
        )
        matched, matcher_audit = self.trusted_matches(local_matches, board, with_audit=True)
        matcher_audit["new_vs_api_football_count"] = sum(
            match.pk not in usable_ids for match, _fixture in matched
        )
        matcher_audit["api_football_overlap_count"] = sum(
            match.pk in usable_ids for match, _fixture in matched
        )
        matcher_audit["local_date_window"] = {
            "start": day_start.isoformat(),
            "end_exclusive": day_end.isoformat(),
            "timezone": settings.TIME_ZONE,
        }
        diagnostic_path = options.get("matcher_diagnostic")
        if diagnostic_path:
            write_json(diagnostic_path, matcher_audit)
            self.stdout.write(f"matcher diagnostic: {diagnostic_path}")
        manifest = self.build_manifest(requested_date, bookmaker, local_matches, matched, usable_ids)

        output_dir = root / "validation" / requested_date.isoformat() / bookmaker
        manifest_path = output_dir / "target_manifest.json"
        # A dry-run is a reproducibility check, not a reusable live freeze.
        if not options["dry_run"]:
            self.freeze_manifest(manifest_path, manifest)

        tournaments = manifest["tournaments"]
        end_rank = options["end_rank"] or len(tournaments)
        selected = [row for row in tournaments if options["start_rank"] <= row["rank"] <= end_rank]
        selected_ranks = {row["rank"] for row in selected}
        selected_targets = [row for row in manifest["targets"] if row["tournament_rank"] in selected_ranks]

        for label, key in (
            ("matcher_profile", "matcher_profile"),
            ("fixture-board row count", "fixture_board_rows"),
            ("local-universe count", "local_universe_count"),
            ("proposal count", "proposal_count"),
            ("trusted-before-one-to-one count", "trusted_before_one_to_one_count"),
            ("duplicate match conflicts", "duplicate_match_conflicts"),
            ("duplicate fixture conflicts", "duplicate_fixture_conflicts"),
            ("final accepted count", "final_accepted_count"),
            ("NEW vs API-Football count", "new_vs_api_football_count"),
        ):
            self.stdout.write(f"{label}: {matcher_audit[key]}")
        for tournament in selected:
            self.stdout.write(
                f"rank={tournament['rank']} tournament={tournament['tournament_id']} "
                f"targets={tournament['target_count']} {tournament['category']} / {tournament['tournament']}"
            )

        def client_factory():
            api_key = os.getenv("ODDSPAPI_API_KEY")
            if not api_key:
                raise CommandError("ODDSPAPI_API_KEY is missing")
            return OddsPapiClient(api_key)

        all_fixtures = collect_batches(
            selected=selected,
            output_dir=output_dir,
            bookmaker=bookmaker,
            max_per_request=max_per_request,
            skip_existing=options["skip_existing"],
            dry_run=options["dry_run"],
            client_factory=client_factory,
            emit=self.stdout.write,
        )

        if options["dry_run"]:
            return
        report = market_report(all_fixtures, selected_targets, bookmaker, market_definitions)
        report_path = output_dir / f"report_r{options['start_rank']:03d}-r{end_rank:03d}.json"
        write_json(report_path, report)
        self.stdout.write(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        self.stdout.write(self.style.SUCCESS(f"report: {report_path}"))
