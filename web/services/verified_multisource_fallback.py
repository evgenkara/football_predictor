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
    ).order_by("-fetched_at", "-pk")[:50]:
        if not isinstance(raw.data, dict):
            continue
        src = raw.data.get("_source")
        permitted = (
            src.get("normalizer") == VERSION
            or (kind == "statistics" and raw.provider == "promiedos"
                and src.get("normalizer") == "promiedos_statistics_bridge_v1")
        ) if isinstance(src, dict) else False
        if not permitted or (
            src.get("provider") != raw.provider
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


# Canonical equivalences for the two existing Match Center response shapes.
# Do not assume equal human labels imply equal measures; these mappings match
# the established API-Football and MatchStatistics metrics exactly.
_METRIC_ALIASES = {
    "Expected Goals": "home_xg",
    "Ball Possession": "home_possession",
    "Total Shots": "home_shots",
    "Shots on Goal": "home_shots_on_goal",
    "Shots off Goal": "home_shots_off_goal",
    "Blocked Shots": "home_blocked_shots",
    "Corner Kicks": "home_corners",
    "Offsides": "home_offsides",
    "Fouls": "home_fouls",
    "Yellow Cards": "home_yellow_cards",
    "Red Cards": "home_red_cards",
    "Goalkeeper Saves": "home_goalkeeper_saves",
    "Total passes": "home_passes",
    "Passes accurate": "home_passes_accurate",
    "Passes %": "home_passes_pct",
}


def _canonical_key(key):
    return _METRIC_ALIASES.get(key, key)


def _provenance_name(name):
    # Existing full Match Center uses "raw" or "normalized", whereas its
    # LIVE response uses the provider ID. Keep older public source labels
    # unchanged and distinguish their actual provenance in new fields.
    return "api_football" if name == "raw" else name


def _present(value):
    """Numeric zero is real data. Only missing strings and placeholders are gaps."""
    return value is not None and value != "" and value != "—"


def _share(home, away):
    """Recompute shares only for two valid nonnegative numeric observations."""
    def val(v):
        if type(v) in (int, float):
            n = float(v)
        elif isinstance(v, str):
            try:
                n = float(v.strip().rstrip("%").strip())
            except ValueError:
                return None
        else:
            return None
        return n if 0 <= n < 1000000 else None
    h, a = val(home), val(away)
    if h is None or a is None or not h + a:
        return None, None
    return round(100 * h / (h + a), 1), round(100 * a / (h + a), 1)


def merge_statistics_fields(original, candidates, *, original_provider="api_football"):
    """Fill missing sides/metrics only; retain per-side evidence and provenance.

    Candidates must already pass source proof and LIVE freshness checks.
    This method is pure, and it never overwrites original source values.
    """
    values = [dict(row) for row in (original or [])
              if isinstance(row, dict) and isinstance(row.get("key"), str)]
    fields = {_canonical_key(row["key"]): row for row in values}
    # Public provenance keys must match the exact visible row["key"], while
    # 'fields' uses canonical aliases only to match equivalent metrics.
    provenance = {
        row["key"]: {
            side: original_provider if _present(row.get(side)) else None
            for side in ("home", "away")
        }
        for row in values
    }
    used = set()
    added = 0
    for provider, rows in candidates:
        for incoming in rows:
            if not isinstance(incoming, dict) or not isinstance(incoming.get("key"), str):
                continue
            key = incoming["key"]
            canonical = _canonical_key(key)
            target = fields.get(canonical)
            if target is None:
                target = dict(incoming)
                target["home"], target["away"] = "—", "—"
                values.append(target)
                fields[canonical] = target
                provenance[key] = {"home": None, "away": None}
            changed = False
            for side in ("home", "away"):
                if not _present(target.get(side)) and _present(incoming.get(side)):
                    target[side] = incoming[side]
                    provenance[target["key"]][side] = provider
                    added += 1
                    changed = True
            if changed:
                used.add(provider)
                target["home_share"], target["away_share"] = _share(
                    target.get("home"), target.get("away")
                )
    return values, provenance, used, added


def add_verified_fallback(match, original, make_stats, make_lineup,
                          make_shared, team_ids, *, live):
    if not isinstance(original, dict):
        return original
    result = dict(original)
    original_stats = result.get("statistics") or []
    primary = result.get("statistics_source")
    candidates, stamps = [], {}
    for stamp, provider, rows in _candidates(match, "statistics"):
        stats = make_stats(rows, match, {})
        if stats:
            candidates.append((provider, stats))
            stamps[provider] = stamp
    merged, sources_by_field, used, added = merge_statistics_fields(
        original_stats, candidates,
        original_provider=_provenance_name(primary) if primary else "api_football",
    )
    result["statistics"] = merged
    result["has_statistics"] = bool(merged)
    if not original_stats and used:
        result["statistics_source"] = next(
            provider for provider, _ in candidates if provider in used
        )
    elif not original_stats:
        result["statistics_source"] = None
    result["statistics_field_sources"] = sources_by_field
    source_set = (
        {_provenance_name(result["statistics_source"])}
        if result.get("statistics_source") else set()
    ) | used
    result["statistics_sources"] = sorted(source_set)
    for provider in used:
        _set_updated(result, stamps[provider], live=live)
    # Preserve verified fresh alternative lineups even in LIVE polling.
    # The browser only refreshes server-rendered match HTML when the XI first
    # appears; native IDs from other providers never become API-Football links.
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
            _set_updated(result, stamp, live=live)
            break
    return result
