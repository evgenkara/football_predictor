"""Append-only, bookmaker-level archive of already fetched API-Football odds.

The archive is an independent SQLite research store: it needs no production
PostgreSQL migration and never calls the provider. A capture is identified by
the existing immutable T24 snapshot id; equal quotes in the same capture are
deduped, while a later real capture remains a distinct time observation.
"""

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from statistics import mean, median, pstdev

from predictions.services.model_arena.market_universe_audit import (
    aware, normalize_market, normalize_outcome, response_blocks, valid_odds,
)

MARKETS = ("1X2", "BTTS", "DOUBLE_CHANCE", "ASIAN_HANDICAP", "TOTAL_GOALS")
SCHEMA_VERSION = 1


def hours_to_kickoff(kickoff, captured_at):
    return (aware(kickoff) - aware(captured_at)).total_seconds() / 3600


def prospective_capture_eligible(snapshot, freeze_started_at):
    captured = aware(snapshot["captured_at"])
    return aware(freeze_started_at) <= captured < aware(snapshot["kickoff"])


def implied_probability(odds):
    if not math.isfinite(odds) or odds <= 1:
        raise ValueError("Odds must be finite and greater than one")
    return 1 / odds


def bookmaker_aggregation(prices):
    values = sorted(float(p) for p in prices)
    if not values or any(not math.isfinite(p) or p <= 1 for p in values):
        raise ValueError("Expected valid bookmaker odds")
    def quantile(q):
        x = (len(values) - 1) * q
        lo = int(x)
        return values[lo] + (values[min(lo + 1, len(values) - 1)] - values[lo]) * (x - lo)
    return dict(bookmaker_count=len(values), mean=mean(values), median=median(values),
                best=max(values), std=pstdev(values), min=min(values), max=max(values),
                range=max(values)-min(values), iqr=quantile(.75)-quantile(.25))


def market_overround(outcome_odds, family):
    expected = {"1X2": {"H", "D", "A"}, "BTTS": {"YES", "NO"}}[family]
    if set(outcome_odds) != expected:
        raise ValueError("Incomplete market")
    return sum(implied_probability(outcome_odds[side]) for side in expected) - 1


def price_movement(first, latest):
    """Two observations of the same bookmaker/market/outcome, ordered in time."""
    a, b = aware(first["captured_at"]), aware(latest["captured_at"])
    hours = (b-a).total_seconds()/3600
    if hours <= 0:
        raise ValueError("Latest observation must be later")
    old, new = float(first["odds"]), float(latest["odds"])
    delta_p = implied_probability(new)-implied_probability(old)
    return dict(odds_first=old, odds_latest=new,
                implied_p_first=implied_probability(old), implied_p_latest=implied_probability(new),
                delta_odds=new-old, delta_implied_probability=delta_p,
                movement_direction="UP" if delta_p > 0 else "DOWN" if delta_p < 0 else "FLAT",
                observation_count=2, hours_between_first_latest=hours,
                movement_per_hour=delta_p/hours)


def outcome_timeline_features(observations):
    ordered = sorted(observations, key=lambda row: aware(row["captured_at"]))
    if len(ordered) < 2:
        raise ValueError("At least two real capture times are required")
    result = price_movement(ordered[0], ordered[-1])
    result["observation_count"] = len(ordered)
    return result


def favorite_rank(outcome_probabilities):
    return {side: i+1 for i, (side, _) in enumerate(
        sorted(outcome_probabilities.items(), key=lambda item: (-item[1], item[0])))}


def favorite_flip(first, latest):
    return min(favorite_rank(first), key=favorite_rank(first).get) != min(
        favorite_rank(latest), key=favorite_rank(latest).get)


def normalize_capture(snapshot):
    """Return rows and reason counts; retain one quote per bookmaker/value/capture."""
    kickoff, captured = aware(snapshot["kickoff"]), aware(snapshot["captured_at"])
    issues = defaultdict(int)
    if captured >= kickoff:
        return [], {"excluded_post_kickoff": 1}
    rows = []
    seen = set()
    for response in response_blocks(snapshot["raw_data"]):
        if not isinstance(response, dict):
            issues["malformed_response"] += 1
            continue
        updated_raw = response.get("update")
        try:
            updated = aware(updated_raw) if updated_raw else None
        except (ValueError, TypeError):
            issues["invalid_provider_timestamp"] += 1
            continue
        if updated is not None and (updated >= kickoff or updated > captured):
            issues["excluded_post_kickoff"] += 1
            continue
        for book in response.get("bookmakers") or []:
            if not isinstance(book, dict):
                issues["malformed_bookmaker"] += 1
                continue
            book_id, book_name = book.get("id"), str(book.get("name") or "")
            book_key = str(book_id) if book_id is not None else book_name
            if not book_key:
                issues["missing_bookmaker"] += 1
                continue
            for bet in book.get("bets") or []:
                if not isinstance(bet, dict):
                    issues["malformed_market"] += 1
                    continue
                family, problem = normalize_market(bet.get("id"), bet.get("name"))
                if problem:
                    issues[problem] += 1
                if family not in MARKETS:
                    continue
                for value in bet.get("values") or []:
                    if not isinstance(value, dict):
                        issues["malformed_value"] += 1
                        continue
                    try:
                        parsed = normalize_outcome(family, value.get("value"), bet.get("id"))
                    except ValueError:
                        parsed = None
                    odds, problem = valid_odds(value.get("odd"))
                    if parsed is None or problem:
                        issues[problem or "invalid_outcome"] += 1
                        continue
                    line, outcome = parsed
                    key = (snapshot["id"], book_key, family, line, outcome, odds, updated.isoformat() if updated else None)
                    if key in seen:
                        issues["duplicate_quote"] += 1
                        continue
                    seen.add(key)
                    rows.append(dict(snapshot_id=snapshot["id"], match_id=snapshot["match_id"],
                                     fixture_id=str(snapshot["fixture_id"]), kickoff=kickoff.isoformat(),
                                     captured_at=captured.isoformat(), source_updated_at=updated.isoformat() if updated else None,
                                     hours_to_kickoff=hours_to_kickoff(kickoff, captured),
                                     bookmaker_id=str(book_id) if book_id is not None else None,
                                     bookmaker_name=book_name, bookmaker_key=book_key,
                                     market_family=family, market_name=str(bet.get("name")),
                                     raw_market_key=str(bet.get("id")), line=line, outcome=outcome,
                                     odds=odds))
    rows.sort(key=lambda row: (row["match_id"], row["market_family"], str(row["line"]),
                               row["outcome"], row["bookmaker_key"], row["odds"]))
    return rows, dict(issues)


def dedupe_key(row):
    fields = ("snapshot_id", "fixture_id", "captured_at", "bookmaker_key", "market_family",
              "line", "outcome", "odds", "source_updated_at")
    return hashlib.sha256(json.dumps([row.get(k) for k in fields], separators=(",", ":")).encode()).hexdigest()


def connect_store(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS captures (
      snapshot_id INTEGER PRIMARY KEY, match_id INTEGER NOT NULL,
      captured_at TEXT NOT NULL, rows_inserted INTEGER NOT NULL,
      excluded_post_kickoff INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS observations (
      dedupe_key TEXT PRIMARY KEY, snapshot_id INTEGER NOT NULL,
      match_id INTEGER NOT NULL, fixture_id TEXT NOT NULL,
      kickoff TEXT NOT NULL, captured_at TEXT NOT NULL,
      source_updated_at TEXT, hours_to_kickoff REAL NOT NULL,
      bookmaker_id TEXT, bookmaker_name TEXT NOT NULL,
      bookmaker_key TEXT NOT NULL, market_family TEXT NOT NULL,
      market_name TEXT NOT NULL, raw_market_key TEXT NOT NULL,
      line REAL, outcome TEXT NOT NULL, odds REAL NOT NULL,
      created_at TEXT NOT NULL,
      FOREIGN KEY(snapshot_id) REFERENCES captures(snapshot_id)
    );
    CREATE INDEX IF NOT EXISTS ix_micro_match ON observations(match_id, captured_at);
    CREATE INDEX IF NOT EXISTS ix_micro_fixture ON observations(fixture_id, captured_at);
    CREATE INDEX IF NOT EXISTS ix_micro_market ON observations(market_family, outcome, captured_at);
    CREATE INDEX IF NOT EXISTS ix_micro_capture ON observations(captured_at);
    """)
    return db


def append_snapshot(db, snapshot):
    """Atomic per-snapshot insert; repeated capture id is immutable."""
    rows, issues = normalize_capture(snapshot)
    columns = ("snapshot_id", "match_id", "fixture_id", "kickoff", "captured_at", "source_updated_at",
               "hours_to_kickoff", "bookmaker_id", "bookmaker_name", "bookmaker_key", "market_family",
               "market_name", "raw_market_key", "line", "outcome", "odds")
    with db:
        if db.execute("SELECT 1 FROM captures WHERE snapshot_id=?", (snapshot["id"],)).fetchone():
            return 0, {"already_archived": 1}
        db.execute("INSERT INTO captures VALUES (?,?,?,?,?)", (snapshot["id"], snapshot["match_id"],
                   aware(snapshot["captured_at"]).isoformat(), len(rows), issues.get("excluded_post_kickoff", 0)))
        created = datetime.now(timezone.utc).isoformat()
        for row in rows:
            db.execute("INSERT INTO observations VALUES (" + ",".join("?" for _ in range(18)) + ")",
                       (dedupe_key(row), *(row[k] for k in columns), created))
    return len(rows), issues


def timeline_report(db):
    report = {}
    bands = ((">24h", 24, math.inf), ("12-24h", 12, 24), ("6-12h", 6, 12),
             ("3-6h", 3, 6), ("1-3h", 1, 3), ("0.5-1h", .5, 1), ("<0.5h", 0, .5))
    for family in ("1X2", "BTTS"):
        counts = [n for (n,) in db.execute("SELECT COUNT(DISTINCT snapshot_id) FROM observations "
                        "WHERE market_family=? GROUP BY match_id", (family,))]
        report[family] = {"matches_ge_"+str(k): sum(n >= k for n in counts) for k in (1, 2, 3, 5, 10)}
        report[family]["median_observations_per_match"] = median(counts) if counts else 0
        report[family]["hours_to_kickoff"] = {label: db.execute(
            "SELECT COUNT(DISTINCT match_id || ':' || snapshot_id) FROM observations "
            "WHERE market_family=? AND hours_to_kickoff>=? AND hours_to_kickoff<?",
            (family, lo, hi)).fetchone()[0] for label, lo, hi in bands}
    report["total_rows"] = db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    report["total_captures"] = db.execute("SELECT COUNT(*) FROM captures").fetchone()[0]
    report["excluded_post_kickoff"] = db.execute("SELECT COALESCE(SUM(excluded_post_kickoff),0) FROM captures").fetchone()[0]
    return report


def verify_freeze(directory):
    directory = Path(directory)
    payload = (directory / "freeze.json").read_bytes()
    expected = (directory / "freeze.sha256").read_text().strip().split()[0]
    if hashlib.sha256(payload).hexdigest() != expected:
        raise ValueError("Microstructure freeze hash mismatch")
    freeze = json.loads(payload)
    if (freeze.get("experiment") != "odds_microstructure_v1"
            or freeze.get("schema_version") != SCHEMA_VERSION
            or tuple(freeze.get("markets", ())) != MARKETS
            or freeze.get("additional_api_requests_per_day") != 0):
        raise ValueError("Microstructure freeze schema/policy mismatch")
    return freeze, expected


def archive_new_snapshots(directory):
    """Read existing DB snapshots only; safe to call after every odds command."""
    from collections import Counter
    from predictions.models import ApiFootballOddsSnapshot

    freeze, _ = verify_freeze(directory)
    started = aware(freeze["capture_started_at"])
    db = connect_store(Path(directory) / "observations.sqlite3")
    counters = Counter()
    try:
        existing = {row[0] for row in db.execute("SELECT snapshot_id FROM captures")}
        query = (
            ApiFootballOddsSnapshot.objects
            .filter(
                available=True,
                captured_at__gte=started,
                snapshot_label="T24",
            )
            .order_by("captured_at", "pk")
        )
        for item in query.iterator(chunk_size=100):
            if item.pk in existing:
                continue
            snapshot = dict(id=item.pk, match_id=item.match_id, fixture_id=item.fixture_id,
                            kickoff=item.kickoff, captured_at=item.captured_at, raw_data=item.raw_data)
            if not prospective_capture_eligible(snapshot, started):
                counters["excluded_outside_prospective_window"] += 1
                continue
            try:
                n, issues = append_snapshot(db, snapshot)
            except (ValueError, TypeError, sqlite3.Error):
                counters["failed_snapshots"] += 1
                continue
            counters["new_captures"] += 1
            counters["new_observations"] += n
            counters.update(issues)
    finally:
        db.close()
    return dict(counters)
