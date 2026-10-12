"""Provider-labeled fallback for already delivered verified stats/lineups.

No provider_data imports on production VPS, no HTTP, no DB writes.
Intentionally does not infer incidents/events from stat lines.
"""
from datetime import datetime, timedelta

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import RawMatchData

VERSION = "verified_multisource_match_center_v1"


def _candidates(match, kind):
    now = timezone.now()
    if (match.status or "").strip().lower() not in ("live", "finished"):
        return []
    results = []
    for raw in RawMatchData.objects.filter(match=match, data_type=kind).exclude(
        provider="api_football",
    ).order_by("-fetched_at", "-pk"):
        if not isinstance(raw.data, dict):
            continue
        src = raw.data.get("_source")
        if not isinstance(src, dict) or (
            src.get("normalizer") != VERSION
            or src.get("provider") != raw.provider
            or type(src.get("snapshot_id")) is not int
            or not str(src.get("external_match_id") or "").strip()
        ):
            continue
        stamp = parse_datetime(str(src.get("snapshot_fetched_at") or ""))
        if stamp is None or timezone.is_naive(stamp) or stamp > now:
            continue
        if (match.status or "").lower() == "live" and stamp < now - timedelta(minutes=12):
            continue
        rows = raw.data.get("response")
        if not isinstance(rows, list) or len(rows) != 2:
            continue
        names = [getattr(match.home_team, "name"), getattr(match.away_team, "name")]
        if any(
            not isinstance(row, dict)
            or not isinstance(row.get("team"), dict)
            or (row["team"].get("name") or "").strip().casefold() != name.strip().casefold()
            for row, name in zip(rows, names)
        ):
            continue
        results.append((stamp, raw.provider, rows))
    return sorted(results, key=lambda row: row[0], reverse=True)


def _set_updated(result, observed, *, live):
    old = result.get("last_updated")
    if isinstance(old, str):
        old = parse_datetime(old)
    if not isinstance(old, datetime) or timezone.is_naive(old):
        old = observed
    elif observed is not None:
        old = max(old, observed)
    if old is not None:
        result["last_updated"] = old.isoformat() if live else old


def add_verified_fallback(match, original, make_stats, make_lineup,
                          make_shared, team_ids, *, live):
    if not isinstance(original, dict):
        return original
    result = dict(original)
    if not result.get("statistics"):
        for stamp, provider, rows in _candidates(match, "statistics"):
            stats = make_stats(rows, match, {})
            if stats:
                result["statistics"] = stats
                result["has_statistics"] = True
                result["statistics_source"] = provider
                _set_updated(result, stamp, live=live)
                break
    if not result.get("statistics"):
        result.setdefault("statistics", [])
        result.setdefault("has_statistics", False)
        result.setdefault("statistics_source", None)
    if live:
        return result

    # Partial lineups remain valid, but fill missing side only from same source.
    missing_home = not result.get("home_lineup")
    missing_away = not result.get("away_lineup")
    if missing_home or missing_away:
        for stamp, provider, rows in _candidates(match, "lineups"):
            home = make_lineup(rows, "home", match, team_ids(match), [], {})
            away = make_lineup(rows, "away", match, team_ids(match), [], {})
            if not home or not away:
                continue
            if missing_home:
                result["home_lineup"] = home
            if missing_away:
                result["away_lineup"] = away
            result["has_lineups"] = bool(
                result.get("home_lineup") or result.get("away_lineup")
            )
            result["shared_pitch_players"] = make_shared(
                result.get("home_lineup"), result.get("away_lineup")
            )
            result["lineup_source"] = provider
            _set_updated(result, stamp, live=False)
            break
    return result
