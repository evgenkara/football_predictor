"""Offline sources for historical corners and yellow-card count modelling.

Priority: normalized MatchStatistics > canonical saved RawMatchData >
verified provider-native Product Sync > verified local provider archive.
Every observation is tied to a canonical Match via a foreign key or a
strictly verified ProviderMatchLink. Missing stats NEVER become zero.
No provider calls, model training, database writes, or fuzzy team matching.
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from football.models import (
    ExternalMatchId, ExternalTeamId, MatchStatistics, RawMatchData,
)
from provider_data.product_models import ProviderProductEntity
from provider_data.models import ProviderMatchLink
from provider_data.archive_models import ProviderArchiveEntityObservation
from predictions.services.pro_set_piece_counts import TARGETS, _valid_count

FINISHED = ("FT", "AET", "PEN", "FINISHED", "finished")
FIELDS = ("home_corners", "away_corners", "home_yellow_cards", "away_yellow_cards")


def _numeric(value):
    if type(value) is int:
        return value if 0 <= value <= 60 else None
    if isinstance(value, str) and value.strip().isdigit():
        n = int(value.strip())
        return n if n <= 60 else None
    return None


def parse_provider_fixture_stats(payload, *, home_native, away_native):
    """Parse only two *explicitly native-ID-matched* home/away team blocks."""
    if (not home_native or not away_native or home_native == away_native
            or not isinstance(payload, dict)):
        return None
    rows = payload.get("response")
    if not isinstance(rows, list) or len(rows) != 2:
        return None
    native = (str(home_native), str(away_native))
    keyed = {}
    for block in rows:
        if not isinstance(block, dict):
            return None
        team = block.get("team")
        if not isinstance(team, dict):
            return None
        tid = str(team.get("id") or "")
        if tid not in native or tid in keyed:
            return None
        stats = block.get("statistics")
        if not isinstance(stats, list) or not stats:
            return None
        keyed[tid] = {
            x.get("type"): _numeric(x.get("value"))
            for x in stats if isinstance(x, dict)
        }
    if set(keyed) != set(native):
        return None
    home = keyed[native[0]]
    away = keyed[native[1]]
    return {
        "home_corners": home.get("Corner Kicks"),
        "away_corners": away.get("Corner Kicks"),
        "home_yellow_cards": home.get("Yellow Cards"),
        "away_yellow_cards": away.get("Yellow Cards"),
    }


def _apply(existing, values, available_at):
    if available_at is None or available_at.tzinfo is None:
        return False
    if not isinstance(values, dict):
        return False
    changed = False
    for field in FIELDS:
        val = values.get(field)
        if existing.get(field) is None and _numeric(val) is not None:
            # Per-metric ceiling is checked when evaluating each target.
            existing[field] = _numeric(val)
            # All used measurements must have been archived by this point.
            old = existing.get("observed_at")
            existing["observed_at"] = max(old, available_at) if old else available_at
            changed = True
    return changed


def load_set_piece_rows(matches, *, limit=3000):
    """Read one bounded canonical fixture cohort and its saved stats.

    Accepts an already filtered, ordered Match QuerySet, or an iterable of
    saved Match model objects. Caller must filter strictly to past FT matches.
    """
    if type(limit) is not int or not 1 <= limit <= 20000:
        raise ValueError("Unbounded historical read")
    cohort = list(matches[:limit])
    ids = [x.pk for x in cohort]
    if not ids:
        return [], {}
    base = {
        m.pk: {
            "match_id": m.pk, "kickoff": m.start_timestamp,
            "tournament_id": m.tournament_id,
            "home_team_id": m.home_team_id,
            "away_team_id": m.away_team_id,
            **dict.fromkeys(FIELDS),
            "observed_at": None,
        }
        for m in cohort
    }
    touched = Counter()

    def write(match_id, values, source, observed_at):
        if match_id not in base:
            return
        if _apply(base[match_id], values, observed_at):
            touched[source] += 1

    # A legacy normalizer can convert a missing card field to 0. Trust
    # normalized counts only when the native full-time RAW explicitly proves
    # the same figure for both source-native teams.
    normalized = list(MatchStatistics.objects.filter(
        match_id__in=ids, provider="api_football",
    ).values(
        "match_id", "raw_source__fetched_at", "raw_source__data", *FIELDS,
    ))

    team_ids = {t for m in cohort for t in (m.home_team_id, m.away_team_id)}
    native_by_team = {}
    for team_pk, native_id in ExternalTeamId.objects.filter(
        provider="api_football", team_id__in=team_ids,
    ).values_list("team_id", "external_id"):
        if team_pk in native_by_team and native_by_team[team_pk] != str(native_id):
            native_by_team[team_pk] = None  # ambiguous: never guess ID
        else:
            native_by_team[team_pk] = str(native_id)

    for stats in normalized:
        row = base.get(stats["match_id"])
        expected = parse_provider_fixture_stats(
            stats["raw_source__data"],
            home_native=native_by_team.get(row["home_team_id"]),
            away_native=native_by_team.get(row["away_team_id"]),
        )
        if expected is not None:
            proven = {
                field: stats[field]
                if expected[field] is not None and stats[field] == expected[field]
                else None
                for field in FIELDS
            }
            write(stats["match_id"], proven, "normalized",
                  stats["raw_source__fetched_at"])

    def from_json(match_id, payload, source, observed_at):
        row = base.get(match_id)
        if not row:
            return
        values = parse_provider_fixture_stats(
            payload,
            home_native=native_by_team.get(row["home_team_id"]),
            away_native=native_by_team.get(row["away_team_id"]),
        )
        write(match_id, values, source, observed_at)

    for raw in RawMatchData.objects.filter(
            match_id__in=ids, provider="api_football",
            data_type="statistics",
    ).values("match_id", "data", "fetched_at"):
        from_json(raw["match_id"], raw["data"], "canonical_raw", raw["fetched_at"])

    # Importer may have verified the match link in a different database.
    # Its stored canonical_id is allowed only for this exact match entity.
    for product in ProviderProductEntity.objects.filter(
        canonical_model="football.match", canonical_id__in=ids,
        provider_slug="api_football", entity_type="match_statistics",
        source_endpoint="/fixtures/statistics",
    ).order_by("-observed_at", "-source_observation_id").values(
        "canonical_id", "data", "observed_at")[:min(20000, len(ids) * 6)]:
        from_json(product["canonical_id"], product["data"], "synced_archive",
                  product["observed_at"])

    # Product archive and the canonical football fixture registry use
    # different identity tables. The former is optional: many ordinary
    # API-Football fixtures have only ExternalMatchId. Both links are exact,
    # provider-native IDs, NOT name/date fuzzy matches.
    verified = {}
    collisions = set()

    def record_fixture(native, match_id):
        native = str(native or "")
        if not native.isdigit() or int(native) <= 0:
            return
        if native in verified and verified[native] != match_id:
            collisions.add(native)
        else:
            verified[native] = match_id

    for native, match_id in ExternalMatchId.objects.filter(
        match_id__in=ids, provider="api_football",
    ).values_list("external_id", "match_id"):
        record_fixture(native, match_id)

    for link in ProviderMatchLink.objects.filter(
        match_id__in=ids, provider__slug="api_football",
        is_verified=True, is_safe=True,
    ).values(
        "match_id", "external_match_id",
        "external_home_team_id", "external_away_team_id",
    ):
        native_fixture = str(link["external_match_id"])
        match_id = link["match_id"]
        if ((link["external_home_team_id"]
             and str(link["external_home_team_id"]) !=
             str(native_by_team.get(base[match_id]["home_team_id"])))
            or (link["external_away_team_id"]
                and str(link["external_away_team_id"]) !=
                str(native_by_team.get(base[match_id]["away_team_id"])))):
            continue
        record_fixture(native_fixture, match_id)

    verified = {
        native: mid for native, mid in verified.items()
        if native not in collisions
    }
    if verified:
        for archived in ProviderArchiveEntityObservation.objects.filter(
            provider__slug="api_football", entity_type="match_statistics",
            receipt__endpoint="/fixtures/statistics",
            receipt__http_status=200,
            receipt__payload_json_valid=True,
            external_id__in=list(verified),
        ).order_by("-observed_at", "-pk").values(
            "external_id", "data", "observed_at",
            "receipt__params",
        )[:min(20000, len(verified) * 6)]:
            native_fixture = archived["external_id"]
            payload = archived["data"]
            receipt_params = archived["receipt__params"]
            match_row = base[verified[native_fixture]]
            observed_at = archived["observed_at"]
            # An in-play snapshot must never be presented as the final
            # statistic of a match that later completed. Old data becomes
            # usable no earlier than its real recorded observation time.
            if (not isinstance(receipt_params, dict)
                    or str(receipt_params.get("fixture") or "") != native_fixture
                    or not isinstance(payload, dict)
                    or str(payload.get("fixture_id") or "") != native_fixture
                    or observed_at is None or observed_at.tzinfo is None
                    or observed_at < match_row["kickoff"] + timedelta(hours=4)):
                continue
            from_json(verified[native_fixture], payload, "verified_archive",
                      observed_at)

    # A match is useful only if two team counts exist for at least one target.
    eligible = [
        row for row in base.values()
        if any(
            _valid_count(row.get(hf), metric=metric)
            and _valid_count(row.get(af), metric=metric)
            for metric, (hf, af, _) in TARGETS.items()
        )
    ]
    return eligible, dict(touched)
