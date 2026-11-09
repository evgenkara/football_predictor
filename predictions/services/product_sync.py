from __future__ import annotations

import gzip
import json
import os
import re
from datetime import (
    datetime,
    time as datetime_time,
    timedelta,
    timezone as dt_timezone,
)
from pathlib import Path
from zoneinfo import ZoneInfo

from django.core.management.color import no_style
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.db.models import F, Q
from django.utils import timezone

from football.models import (
    ExternalTeamId,
    ExternalTournamentId,
    Match,
    RawMatchData,
    Season,
    Team,
    Tournament,
    TournamentStandings,
)
from web.services.media import official_pfl_logo_source

from predictions.models import (
    ApiFootballInjurySnapshot,
    ApiFootballOddsSnapshot,
    ApiFootballPredictionSnapshot,
    CanonicalOddsQuote,
    MagicscorePredictionSnapshot,
    OfficialPick,
)


SCHEMA_VERSION = 5
ARCHIVE_DELIVERY_SCHEMA_VERSION = 6  # opt-in: old VPS importer must reject
PREMATCH_PRODUCT_SCHEMA_VERSION = 7  # old importers must fail, never ignore
MODEL_VERSION = "magicscore_1x2_v0.9.1"
SNAPSHOT_LABEL = "PROSPECTIVE"


class ProductSyncJSONEncoder(DjangoJSONEncoder):
    """Django JSON encoder preserving full datetime precision."""

    def default(self, obj):
        if isinstance(obj, datetime):
            return obj.isoformat(timespec="microseconds")

        return super().default(obj)

MODEL_ORDER = (
    ("football.Tournament", Tournament),
    ("football.Team", Team),
    (
        "football.ExternalTournamentId",
        ExternalTournamentId,
    ),
    (
        "football.ExternalTeamId",
        ExternalTeamId,
    ),
    ("football.Season", Season),
    ("football.Match", Match),
    (
        "football.RawMatchData",
        RawMatchData,
    ),
    (
        "football.TournamentStandings",
        TournamentStandings,
    ),
    (
        "predictions.ApiFootballOddsSnapshot",
        ApiFootballOddsSnapshot,
    ),
    (
        "predictions.MagicscorePredictionSnapshot",
        MagicscorePredictionSnapshot,
    ),
    (
        "predictions.OfficialPick",
        OfficialPick,
    ),
)

# Additive opt-in section: older export files still import unchanged.
# No provider RAW is transmitted to the site.
PUBLIC_ODDS_SECTION = "predictions.CanonicalOddsQuote"
PREMATCH_PREDICTION_SECTION = "predictions.ApiFootballPredictionSnapshot"
PREMATCH_INJURY_SECTION = "predictions.ApiFootballInjurySnapshot"
PREMATCH_ACK_LABEL = "prematch_t48_ack"
PREMATCH_V7_ENV = "MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED"
PUBLIC_ODDS_PROVIDERS = ("api_football", "beton_altenar", "propline", "the_odds_api")

EXCLUDED_FIELDS = {
    "football.Tournament": set(),
    "football.Team": {"raw_data"},
    "football.ExternalTournamentId": set(),
    "football.ExternalTeamId": set(),
    "football.Season": {"raw_data"},
    "football.Match": {"raw_data"},
    "football.RawMatchData": set(),
    "football.TournamentStandings": set(),
    # Official Pick freezes all publication-relevant odds values.
    # The raw bookmaker envelope is not required on the product VPS.
    "predictions.ApiFootballOddsSnapshot": {"raw_data"},
    PREMATCH_PREDICTION_SECTION: {"raw_data"},
    PREMATCH_INJURY_SECTION: {"raw_data"},
    PUBLIC_ODDS_SECTION: {"source_provenance", "oddspapi_snapshot"},
    "predictions.MagicscorePredictionSnapshot": set(),
    "predictions.OfficialPick": set(),
}


def _field_names(label, model):
    excluded = EXCLUDED_FIELDS[label]

    return [
        field.attname
        for field in model._meta.concrete_fields
        if field.name not in excluded
    ]


def _records(label, model, queryset):
    fields = _field_names(label, model)

    return {
        "fields": fields,
        "rows": list(
            queryset
            .order_by("pk")
            .values(*fields)
        ),
    }


def prematch_product_v7_enabled():
    value = os.getenv(PREMATCH_V7_ENV, "0")
    if value not in {"0", "1"}:
        raise RuntimeError(f"{PREMATCH_V7_ENV} must be 0 or 1")
    return value == "1"


# Compact LIVE clock carries only the verified minute and canonical match ID.
# Match.raw_data remains excluded from regular Product Sync.
LIVE_CLOCK_FIELDS = ["match_id", "updated_at", "elapsed", "short"]
LIVE_CLOCK_STATUSES = frozenset({"1H", "2H", "HT", "ET", "BT", "P", "LIVE"})


def _live_clock_rows(matches):
    rows = []
    for pk, updated_at, raw in (
        matches.filter(status__iexact="live")
        .values_list("pk", "updated_at", "raw_data")
        .iterator(chunk_size=500)
    ):
        if not isinstance(raw, dict):
            continue
        api = raw.get("api_football") or {}
        if not isinstance(api, dict):
            continue
        fixture = api.get("fixture") or {}
        status = (
            (fixture.get("status") if isinstance(fixture, dict) else None)
            or api.get("status")
            or {}
        )
        if not isinstance(status, dict):
            continue
        elapsed = status.get("elapsed")
        if isinstance(elapsed, bool) or not isinstance(elapsed, (int, str)):
            continue
        if isinstance(elapsed, str) and not elapsed.strip().isdigit():
            continue
        minute = int(elapsed)
        if not 0 <= minute <= 150 or updated_at is None:
            continue
        short = str(status.get("short") or "").strip().upper()
        rows.append({
            "match_id": pk,
            "updated_at": updated_at,
            "elapsed": minute,
            "short": short if short in LIVE_CLOCK_STATUSES else "",
        })
    return rows


def _canonical_dependency_sections(matches):
    team_ids = set(
        matches.values_list("home_team_id", flat=True)
    )
    team_ids.update(
        matches.values_list("away_team_id", flat=True)
    )

    season_ids = set(
        matches.values_list("season_id", flat=True)
    )
    season_ids.discard(None)

    seasons = Season.objects.filter(
        pk__in=season_ids
    )

    tournament_ids = set(
        matches.values_list(
            "tournament_id",
            flat=True,
        )
    )
    tournament_ids.update(
        seasons.values_list(
            "tournament_id",
            flat=True,
        )
    )
    tournament_ids.discard(None)

    return {
        "football.Tournament": _records(
            "football.Tournament",
            Tournament,
            Tournament.objects.filter(
                pk__in=tournament_ids
            ),
        ),
        "football.Team": _records(
            "football.Team",
            Team,
            Team.objects.filter(pk__in=team_ids),
        ),
        "football.ExternalTournamentId": _records(
            "football.ExternalTournamentId",
            ExternalTournamentId,
            ExternalTournamentId.objects.filter(
                tournament_id__in=tournament_ids,
                provider="api_football",
            ),
        ),
        "football.ExternalTeamId": _records(
            "football.ExternalTeamId",
            ExternalTeamId,
            ExternalTeamId.objects.filter(
                team_id__in=team_ids,
                provider="api_football",
            ),
        ),
        "football.Season": _records(
            "football.Season",
            Season,
            seasons,
        ),
        "football.Match": _records(
            "football.Match",
            Match,
            matches,
        ),
        "web.LiveClock": {
            "fields": LIVE_CLOCK_FIELDS,
            "rows": _live_clock_rows(matches),
        },
    }


def _empty_section(label, model):
    return _records(
        label,
        model,
        model.objects.none(),
    )


def _saved_api_player_nationalities(native_ids, *, now):
    """Recover explicit nationality from already stored API /players profiles.

    Require the exact native team ID in each player's season-statistics row.
    Ignore unrelated teams, namematches, legacy fixture-only data and missing
    external payloads. This is a bounded offline read: HTTP=0.
    """
    from provider_data.models import ProviderRawSnapshot
    from web.services.player_nationality import country_code

    result = {}
    if not native_ids:
        return result
    snapshots = (
        ProviderRawSnapshot.objects.filter(
            provider__slug="api_football",
            endpoint="/players",
            capability__in=("historical_player_stats", "player_identity"),
            external_team_id__in=native_ids,
            fetched_at__gte=now - timedelta(days=180),
            fetched_at__lte=now,
            semantic_status="success",
        )
        .order_by("-fetched_at", "-pk")
        .values_list("external_team_id", "payload")[:3000]
    )
    for team_native, payload in snapshots.iterator(chunk_size=10):
        rows = payload.get("response") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            player = row.get("player")
            stats = row.get("statistics")
            if not isinstance(player, dict) or not isinstance(stats, list):
                continue
            pid = player.get("id")
            if not str(pid or "").isdigit():
                continue
            code = country_code(player.get("nationality"))
            if not code:
                continue
            if not any(
                isinstance(stat, dict)
                and isinstance(stat.get("team"), dict)
                and str(stat["team"].get("id")) == str(team_native)
                for stat in stats
            ):
                continue
            result.setdefault((str(team_native), str(pid)), code)
    # The official /players/profiles endpoint has nationality WITHOUT
    # statistics[].team. API-Football player IDs are globally stable; bind
    # only when the same native player ID is present in a verified roster.
    # No HTTP, no team/name guessing, and no dependency on current season.
    profile_snapshots = (
        ProviderRawSnapshot.objects.filter(
            provider__slug="api_football",
            endpoint__in=("/players/profiles", "players/profiles"),
            semantic_status="success",
            fetched_at__gte=now - timedelta(days=365),
            fetched_at__lte=now,
        ).order_by("-fetched_at", "-pk")
        .values_list("payload")[:12000]
    )
    for (payload,) in profile_snapshots.iterator(chunk_size=50):
        rows = payload.get("response") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            player = row.get("player") if isinstance(row, dict) else None
            if not isinstance(player, dict):
                continue
            pid = player.get("id")
            if not str(pid or "").isdigit():
                continue
            code = country_code(player.get("nationality"))
            if code:
                result.setdefault(("__profile__", str(pid)), code)
    return result


def _public_roster_rows(matches, *, extra_team_ids=()):
    """Deliver only complete current verified club rosters, never raw JSON."""
    from datetime import datetime
    ids=set(matches.values_list("home_team_id",flat=True))
    ids.update(matches.values_list("away_team_id",flat=True))
    ids.update(extra_team_ids)
    api_id_by_team = dict(ExternalTeamId.objects.filter(
        team_id__in=ids, provider="api_football"
    ).values_list("team_id","external_id"))
    now=timezone.now()
    api_nationalities = _saved_api_player_nationalities(
        set(api_id_by_team.values()), now=now,
    )
    from web.services.media import player_photo_url, official_pfl_player_photo_url
    from web.services.player_nationality import country_code

    result=[]
    for team_id, raw in Team.objects.filter(pk__in=ids).values_list(
        "pk","raw_data"
    ).iterator(chunk_size=200):
        fields=raw if isinstance(raw,dict) else {}
        bsd=fields.get("bsd_current_squad") or {}
        api=fields.get("api_football_current_squad") or {}
        pfl=fields.get("pfl_official_current_squad") or {}
        provider=""
        native=""
        roster={}
        def usable(data, days):
            if not isinstance(data,dict):
                return False
            try:
                stamp=datetime.fromisoformat(str(data["captured_at"]))
            except (KeyError, ValueError, TypeError):
                return False
            return bool(timezone.is_aware(stamp)
                        and now-timedelta(days=days)<=stamp<=now
                        and isinstance(data.get("players"),list)
                        and 11<=len(data["players"])<=100)
        if (usable(pfl,14) and pfl.get("identity_verified") is True
                and pfl.get("source") == "pfl.ua/team/view"):
            provider="pfl_official"
            roster=pfl
            native=str(pfl.get("team_external_id") or "")
            age_days=14
        elif usable(bsd,12) and bsd.get("identity_verified") is True:
            provider="bsd_football"
            roster=bsd
            native=str(bsd.get("team_external_id") or "")
            age_days=12
        elif (usable(api,30)
              and str(api.get("team_api_id") or "")
              ==str(api_id_by_team.get(team_id) or "")
              and api_id_by_team.get(team_id) is not None):
            provider="api_football"
            roster=api
            native=str(api.get("team_api_id") or "")
            age_days=30
        else:
            continue
        players=roster.get("players")
        captured=roster.get("captured_at")
        if not isinstance(captured,str) or not isinstance(players,list):
            continue
        if not native.isdigit() or not 11<=len(players)<=100:
            continue
        try:
            stamp=datetime.fromisoformat(captured)
        except ValueError:
            continue
        if timezone.is_naive(stamp) or not now-timedelta(days=age_days)<=stamp<=now:
            continue
        clean=[]
        seen=set()
        for row in players:
            if not isinstance(row,dict) or not str(row.get("id") or "").isdigit():
                break
            if str(row["id"]) in seen or not str(row.get("name") or "").strip():
                break
            seen.add(str(row["id"]))
            player = {
                key:row.get(key) for key in (
                    "id","name","number","position","age",
                    "availability","injury_type","injury_expected_return",
                )
            }
            if provider == "api_football":
                # Strict first-party ID -> first-party media URL only.
                # Explicit season profile citizenship needs same provider team.
                # No image HTTP request and no BSD/PFL cross-provider guessing.
                player["photo"] = player_photo_url(row["id"], row.get("photo"))
                player["nationality"] = (
                    country_code(row.get("nationality"))
                    or api_nationalities.get((native, str(row["id"])), "")
                    or api_nationalities.get(("__profile__", str(row["id"])), "")
                )
            else:
                # PFL citizenship is parsed from its official page, BSD only
                # from the provider's explicit player field.
                player["nationality"] = country_code(row.get("nationality")) or ""
                if provider == "pfl_official":
                    player["photo"] = official_pfl_player_photo_url(row.get("photo"))
            clean.append(player)
        if len(clean)!=len(players):
            continue
        result.append({
            "team_id":team_id, "captured_at":captured,
            "provider":provider, "external_team_id":native,
            "players":clean,
        })
    return result


def _import_public_rosters(section):
    """Monotonic import of a whitelisted optional v5 section only."""
    if section is None:
        return {"source":0,"created":0,"updated":0,"unchanged":0}
    columns=["team_id","captured_at","provider","external_team_id","players"]
    if not isinstance(section,dict) or section.get("fields")!=columns:
        raise RuntimeError("Invalid public roster section")
    rows=section.get("rows")
    # Site currently contains >12k canonical clubs; future roster coverage
    # must not silently turn a healthy full Product Sync into a failed import.
    if not isinstance(rows,list) or len(rows)>20000:
        raise RuntimeError("Invalid public roster rows")
    seen=set()
    saved=unchanged=0
    for row in rows:
        if not isinstance(row,dict) or set(row)!=set(columns):
            raise RuntimeError("Malformed product roster row")
        team_id=row["team_id"]
        if type(team_id) is not int or team_id in seen:
            raise RuntimeError("Duplicate or invalid product roster team")
        seen.add(team_id)
        provider=row["provider"]
        native=str(row["external_team_id"])
        if provider not in ("bsd_football","api_football","pfl_official") or not native.isdigit():
            raise RuntimeError("Untrusted roster source")
        stamp=datetime.fromisoformat(row["captured_at"])
        if timezone.is_naive(stamp):
            raise RuntimeError("Naive product roster timestamp")
        players=row["players"]
        if not isinstance(players,list) or not 11<=len(players)<=100:
            raise RuntimeError("Invalid roster players")
        # Reject untrusted arbitrary nationality strings on import. Older
        # v5 payloads without a nationality field remain supported.
        from web.services.player_nationality import country_code
        for player in players:
            if not isinstance(player,dict):
                raise RuntimeError("Invalid roster player")
            nationality = player.get("nationality")
            if nationality and country_code(nationality) is None:
                raise RuntimeError("Unknown roster nationality")
            if provider == "pfl_official" and player.get("photo"):
                from web.services.media import official_pfl_player_photo_url
                if official_pfl_player_photo_url(player["photo"]) != player["photo"]:
                    raise RuntimeError("Untrusted PFL player photo")
        team=Team.objects.select_for_update().filter(pk=team_id).first()
        if team is None:
            raise RuntimeError("Roster points to absent Team")
        if provider=="api_football" and not ExternalTeamId.objects.filter(
            team_id=team_id,provider="api_football",external_id=native
        ).exists():
            raise RuntimeError("API team roster identity mismatch")
        raw=dict(team.raw_data or {})
        dest={"bsd_football":"bsd_current_squad",
              "api_football":"api_football_current_squad",
              "pfl_official":"pfl_official_current_squad"}[provider]
        existing=raw.get(dest) or {}
        previous_stamp = existing.get("captured_at") or ""
        if previous_stamp > row["captured_at"]:
            unchanged+=1
            continue
        if previous_stamp == row["captured_at"]:
            # API/BSD cannot replace same-capture identities, but can gain
            # strictly missing nationality or approved first-party photo
            # fields. This upgrades existing VPS rosters immediately, without
            # pretending a historical snapshot was collected again.
            if provider != "pfl_official":
                expected_native = (
                    existing.get("team_api_id") if provider == "api_football"
                    else existing.get("team_external_id")
                )
                old_players = existing.get("players")
                if (str(expected_native or "") != native
                        or not isinstance(old_players, list)
                        or len(old_players) != len(players)
                        or any(
                            not isinstance(old, dict)
                            or str(old.get("id")) != str(new.get("id"))
                            or old.get("name") != new.get("name")
                            for old, new in zip(old_players, players)
                        )):
                    unchanged += 1
                    continue
                enhanced = []
                enhanced_any = False
                for old, new in zip(old_players, players):
                    entry = dict(old)
                    if not entry.get("nationality") and new.get("nationality"):
                        entry["nationality"] = new["nationality"]
                        enhanced_any = True
                    if (provider == "api_football"
                            and not entry.get("photo") and new.get("photo")):
                        from web.services.media import player_photo_url
                        entry["photo"] = player_photo_url(
                            entry.get("id"), new["photo"]
                        )
                        enhanced_any = True
                    enhanced.append(entry)
                if enhanced_any:
                    updated_roster = dict(existing)
                    updated_roster["players"] = enhanced
                    raw[dest] = updated_roster
                    team.raw_data = raw
                    team.save(update_fields=["raw_data"])
                    saved += 1
                else:
                    unchanged += 1
                continue
            # Original PFL repair: same observed HTML may be re-parsed to
            # restore missing surnames or add its explicit citizenship.
            if existing.get("players") == players:
                unchanged += 1
                continue
        if provider in ("bsd_football","pfl_official"):
            raw[dest]={
                "provider":provider,"team_external_id":native,
                "captured_at":row["captured_at"],"identity_verified":True,
                "source":("pfl.ua/team/view" if provider=="pfl_official"
                          else "product_sync_verified_roster_v2"),
                "count":len(players),"players":players,
            }
        else:
            raw[dest]={
                "team_api_id":int(native),"captured_at":row["captured_at"],
                "source":"api_football/players/squads",
                "count":len(players),"players":players,
            }
        team.raw_data=raw
        team.save(update_fields=["raw_data"])
        saved+=1
    return {"source":len(rows),"created":0,"updated":saved,
            "unchanged":unchanged}



# Optional schema-v5 team crest section. Expose only validated official
# artwork URL metadata, not Team.raw_data or provider source envelopes.
PFL_LOGO_FIELDS = ["team_id", "provider", "external_team_id",
                   "logo_url", "group", "captured_at"]
PFL_LOGO_PATTERN = re.compile(
    r"^https://pfl\.ua/upload/tv/(1|2a|2b)/([1-9][0-9]*)\.png$"
)


def _valid_pfl_logo_row(row, *, now=None):
    if not isinstance(row, dict) or set(row) != set(PFL_LOGO_FIELDS):
        return False
    if type(row["team_id"]) is not int or row["team_id"] <= 0:
        return False
    if row["provider"] != "pfl_official":
        return False
    native = str(row["external_team_id"])
    group = row["group"]
    url = row["logo_url"]
    if not isinstance(group, str) or not isinstance(url, str):
        return False
    # Exact native-ID+group+URL allowlist includes the one verified
    # official Atlet Kyiv club-page image; all other PFL logos retain
    # their original strict TV path validation.
    if official_pfl_logo_source(group, native, url) is None:
        return False
    try:
        stamp = datetime.fromisoformat(row["captured_at"])
    except (ValueError, TypeError, KeyError):
        return False
    check_at = now or timezone.now()
    return bool(timezone.is_aware(stamp)
                and check_at - timedelta(days=45) <= stamp <= check_at)


def _public_pfl_logo_rows(matches, *, extra_team_ids=()):
    ids = set(matches.values_list("home_team_id", flat=True))
    ids.update(matches.values_list("away_team_id", flat=True))
    ids.update(extra_team_ids)
    now = timezone.now()
    out = []
    for pk, data in Team.objects.filter(pk__in=ids).values_list(
        "pk", "raw_data"
    ).iterator(chunk_size=250):
        raw = data if isinstance(data, dict) else {}
        logo = raw.get("pfl_official_logo") or {}
        if not isinstance(logo, dict) or logo.get("identity_verified") is not True:
            continue
        group = logo.get("group")
        if logo.get("source") != official_pfl_logo_source(
                group, logo.get("team_external_id"), logo.get("url")):
            continue
        row = {
            "team_id": pk, "provider": "pfl_official",
            "external_team_id": str(logo.get("team_external_id") or ""),
            "logo_url": logo.get("url"),
            "group": group, "captured_at": logo.get("captured_at"),
        }
        if _valid_pfl_logo_row(row, now=now):
            out.append(row)
    return out


def _import_public_pfl_logos(section):
    if section is None:
        return {"source": 0, "created": 0, "updated": 0, "unchanged": 0}
    if (not isinstance(section, dict) or section.get("fields") != PFL_LOGO_FIELDS
            or not isinstance(section.get("rows"), list)
            or len(section["rows"]) > 5000):
        raise RuntimeError("Invalid PFL team logo section")
    rows = section["rows"]
    now = timezone.now()
    seen = set()
    for row in rows:
        if not _valid_pfl_logo_row(row, now=now):
            raise RuntimeError("Invalid PFL team logo row")
        if row["team_id"] in seen:
            raise RuntimeError("Duplicate PFL team logo team ID")
        seen.add(row["team_id"])
    updated = unchanged = 0
    for row in rows:
        team = Team.objects.select_for_update().filter(pk=row["team_id"]).first()
        if team is None:
            raise RuntimeError("PFL logo points to absent team")
        raw = dict(team.raw_data or {})
        previous = raw.get("pfl_official_logo") or {}
        if not isinstance(previous, dict):
            previous = {}
        if previous.get("captured_at", "") > row["captured_at"]:
            unchanged += 1
            continue
        content = {
            "provider": "pfl_official",
            "team_external_id": row["external_team_id"],
            "url": row["logo_url"],
            "group": row["group"],
            "captured_at": row["captured_at"],
            "identity_verified": True,
            "source": official_pfl_logo_source(
                row["group"], row["external_team_id"], row["logo_url"]
            ),
        }
        if previous == content:
            unchanged += 1
            continue
        raw["pfl_official_logo"] = content
        team.raw_data = raw
        team.save(update_fields=["raw_data"])
        updated += 1
    return {"source": len(rows), "created": 0,
            "updated": updated, "unchanged": unchanged}



def _extra_verified_pfl_logo_team_ids(*, now=None):
    """Include eligible verified official PFL club logos outside match window.

    A club need not play in the next 14 days to have a public team page.
    This is for FULL Product Sync only, not LIVE delta / model contexts.
    """
    now = now or timezone.now()
    result = set()
    for pk, raw in Team.objects.filter(
        raw_data__has_key="pfl_official_logo"
    ).values_list("pk", "raw_data").iterator(chunk_size=100):
        logo = (raw or {}).get("pfl_official_logo") or {}
        if not isinstance(logo, dict) or logo.get("identity_verified") is not True:
            continue
        group = logo.get("group")
        native = str(logo.get("team_external_id") or "")
        url = logo.get("url")
        if logo.get("source") != official_pfl_logo_source(group, native, url):
            continue
        row = {
            "team_id": pk, "provider": "pfl_official",
            "external_team_id": native, "logo_url": url,
            "group": group, "captured_at": logo.get("captured_at"),
        }
        if _valid_pfl_logo_row(row, now=now):
            result.add(pk)
    if len(result) > 100:
        raise RuntimeError("PFL product club limit exceeded")
    return result


def _add_verified_pfl_club_dependencies(sections, extra_ids):
    """Add only Team/ExternalTeamId rows, never unrelated fixtures/raw."""
    existing_ids = {r["id"] for r in sections["football.Team"]["rows"]}
    add_ids = set(extra_ids) - existing_ids
    if not add_ids:
        return
    teams = _records(
        "football.Team", Team, Team.objects.filter(pk__in=add_ids)
    )["rows"]
    if len(teams) != len(add_ids):
        raise RuntimeError("Missing verified PFL product Team")
    sections["football.Team"]["rows"].extend(teams)
    sections["football.Team"]["rows"].sort(key=lambda row: row["id"])
    existing_ext = {
        r["id"] for r in sections["football.ExternalTeamId"]["rows"]
    }
    extra_ext = _records(
        "football.ExternalTeamId",
        ExternalTeamId,
        ExternalTeamId.objects.filter(
            team_id__in=add_ids, provider="api_football"
        ),
    )["rows"]
    sections["football.ExternalTeamId"]["rows"].extend(
        row for row in extra_ext if row["id"] not in existing_ext
    )
    sections["football.ExternalTeamId"]["rows"].sort(
        key=lambda row: row["id"]
    )


def select_seasonal_match_batch(*, now, after_id, limit, horizon_days):
    """Bounded round-robin publication of distant scheduled matches, ALL leagues.

    Existing v5 importer uses idempotent upserts; a cursor advances only after
    verified VPS ACK by the caller. A completed pass wraps to zero. No source
    HTTP or per-league whitelist. Never select provisional TBD kickoff rows.
    """
    if not isinstance(after_id, int) or after_id < 0:
        raise ValueError("Invalid seasonal publication cursor")
    if not isinstance(limit, int) or not 1 <= limit <= 4000:
        raise ValueError("Seasonal publication batch must be 1..4000")
    if not isinstance(horizon_days, int) or not 30 <= horizon_days <= 460:
        raise ValueError("Seasonal horizon must be 30..460 days")
    queryset = Match.objects.filter(
        start_timestamp__gt=now + timedelta(days=13),
        start_timestamp__lt=now + timedelta(days=horizon_days),
        status__in=("scheduled", "postponed"),
    )
    def page(after):
        return list(
            queryset.filter(pk__gt=after).order_by("pk")
            .values_list("pk", flat=True)[:limit + 1]
        )
    ids = page(after_id)
    if not ids and after_id:
        ids = page(0)
    has_more = len(ids) > limit
    selected = ids[:limit]
    # Returning 0 after the terminal page guarantees a later full rescan.
    through = selected[-1] if selected and has_more else 0
    return selected, through, has_more


def build_product_payload(
    *,
    past_days=3,
    future_days=14,
    future_calendar_timezone=None,
    now=None,
    archive_after_id=None,
    seasonal_match_ids=(),
):
    now = now or timezone.now()
    prematch_v7 = (
        archive_after_id is None
        and prematch_product_v7_enabled()
    )

    window_start = now - timedelta(days=past_days)
    if future_calendar_timezone:
        zone = ZoneInfo(future_calendar_timezone)
        local_end_date = (
            now.astimezone(zone).date()
            + timedelta(days=future_days + 1)
        )
        window_end = datetime.combine(
            local_end_date,
            datetime_time.min,
            tzinfo=zone,
        ).astimezone(dt_timezone.utc)
    else:
        window_end = now + timedelta(days=future_days)

    # Keep the dynamic 3d/14d product window unchanged. Only the ordinary
    # schema-v5 Full Product Sync adds a *bounded* distant fixture page,
    # without distant raw events, lineups, or player statistics.
    distant_ids = tuple(seasonal_match_ids) if archive_after_id is None else ()
    product_matches = Match.objects.filter(
        Q(start_timestamp__gte=window_start, start_timestamp__lt=window_end)
        | Q(pk__in=distant_ids)
    )

    match_ids = list(
        product_matches.values_list(
            "pk",
            flat=True,
        )
    )

    matches = product_matches

    # Product Match Center data is intentionally bounded.
    #
    # We do NOT copy the historical RawMatchData archive
    # to the public VPS.
    match_center_start = (
        now - timedelta(hours=30)
    )

    match_center_end = (
        now + timedelta(hours=6)
    )

    match_center_match_ids = list(
        product_matches
        .filter(
            start_timestamp__gte=match_center_start,
            start_timestamp__lt=match_center_end,
        )
        .values_list(
            "pk",
            flat=True,
        )
    )

    standings_season_ids = set(
        product_matches.values_list(
            "season_id",
            flat=True,
        )
    )
    standings_season_ids.discard(None)

    standings_seasons = Season.objects.filter(
        pk__in=standings_season_ids
    )

    standings_tournament_ids = set(
        product_matches.values_list(
            "tournament_id",
            flat=True,
        )
    )
    standings_tournament_ids.update(
        standings_seasons.values_list(
            "tournament_id",
            flat=True,
        )
    )
    standings_tournament_ids.discard(None)

    # Keep canonical / LIVE RAW within the existing 30-hour bound.
    # M1 additionally delivers only already-verified BSD/GOAL stats/XI for
    # finished matches in this export's ordinary bounded past_days window.
    # This does not replicate the full historical provider RAW archive.
    historic_verified_raw = (
        Q(
            match_id__in=product_matches.filter(
                status="finished",
                start_timestamp__lt=match_center_start,
            ).values("pk"),
        )
        & (
            Q(
                provider__in=("bsd_football", "goal_api", "pfl_official"),
                data_type__in=(
                    RawMatchData.DataType.STATISTICS,
                    RawMatchData.DataType.LINEUPS,
                ),
            )
            | Q(
                provider="pfl_official",
                data_type=RawMatchData.DataType.EVENT,
                data___source__source_normalizer__in=(
                        "pfl_postmatch_timeline_v1", "pfl_postmatch_timeline_v2",
                        "pfl_postmatch_timeline_v3", "pfl_postmatch_timeline_v4", "pfl_postmatch_timeline_v5", "pfl_postmatch_timeline_v6", "pfl_postmatch_timeline_v7",
                    ),
            )
        )
        & Q(data___source__normalizer="verified_multisource_match_center_v1")
    )
    match_center_raw = RawMatchData.objects.filter(
        (
            Q(match_id__in=match_center_match_ids)
            & (
                Q(
                    provider="api_football",
                    data_type__in=(
                        RawMatchData.DataType.FIXTURE,
                        RawMatchData.DataType.EVENT,
                        RawMatchData.DataType.STATISTICS,
                        RawMatchData.DataType.LINEUPS,
                        RawMatchData.DataType.PLAYERS,
                    ),
                )
                | Q(provider="promiedos", data_type=RawMatchData.DataType.STATISTICS)
                | Q(
                    data_type__in=(
                        RawMatchData.DataType.STATISTICS,
                        RawMatchData.DataType.LINEUPS,
                    ),
                    data___source__normalizer="verified_multisource_match_center_v1",
                )
                | Q(
                    provider="pfl_official",
                    data_type=RawMatchData.DataType.EVENT,
                    data___source__normalizer="verified_multisource_match_center_v1",
                    data___source__source_normalizer__in=(
                        "pfl_postmatch_timeline_v1", "pfl_postmatch_timeline_v2",
                        "pfl_postmatch_timeline_v3", "pfl_postmatch_timeline_v4", "pfl_postmatch_timeline_v5", "pfl_postmatch_timeline_v6", "pfl_postmatch_timeline_v7",
                    ),
                )
            )
        )
        | historic_verified_raw
    )

    standings = (
        TournamentStandings.objects
        .filter(
            tournament_id__in=standings_tournament_ids,
            season_id__in=standings_season_ids,
            provider="api_football",
        )
    )

    snapshots = (
        MagicscorePredictionSnapshot.objects
        .filter(
            match_id__in=match_ids,
            model_version=MODEL_VERSION,
            snapshot_label__iexact=SNAPSHOT_LABEL,
        )
    )

    official_picks = (
        OfficialPick.objects
        .filter(
            match_id__in=match_ids,
            selection_version__in=(
                OfficialPick.SELECTION_VERSION_V1,
                OfficialPick.SELECTION_VERSION_V2,
            ),
        )
    )

    official_odds_snapshot_ids = list(
        official_picks.values_list(
            "odds_snapshot_id",
            flat=True,
        )
    )

    official_odds_snapshots = (
        ApiFootballOddsSnapshot.objects
        .filter(
            pk__in=official_odds_snapshot_ids,
        )
    )

    # Bounded, typed provider context only. Raw provider envelopes remain in
    # the collector database; source predictions are observations and are not
    # imported as Magicscore/PRO/Telegram probabilities.
    if prematch_v7:
        prematch_predictions = ApiFootballPredictionSnapshot.objects.filter(
            match_id__in=match_ids,
            available=True,
            kickoff=F("match__start_timestamp"),
            captured_at__lt=F("kickoff"),
        )
        prematch_injuries = ApiFootballInjurySnapshot.objects.filter(
            match_id__in=match_ids,
            available=True,
            kickoff=F("match__start_timestamp"),
            captured_at__lt=F("kickoff"),
        )

    # Explicitly ship only current, causal, normalized odds for website use.
    # All providers have been matched upstream; no raw API receipts, oddsPapi,
    # provider secrets or research artifacts go to VPS.
    public_quotes = (
        CanonicalOddsQuote.objects.filter(
            match_id__in=match_ids,
            match__start_timestamp__gt=now,
            provider__in=PUBLIC_ODDS_PROVIDERS,
            period="FULL_TIME",
            team_scope="NONE",
            captured_at__gte=now - timedelta(hours=48),
            captured_at__lte=now,
            captured_at__lt=F("match__start_timestamp"),
            source_snapshot_key__isnull=False,
        )
        .exclude(source_snapshot_key="")
        .filter(
            Q(market_family__in=("RESULT_1X2", "BTTS"), line__isnull=True)
            | Q(market_family="TOTALS", line=2.5)
        )
        .filter(Q(source_updated_at__isnull=True) | Q(source_updated_at__lte=now))
    )

    sections = {
        **_canonical_dependency_sections(matches),
        "football.RawMatchData": _records(
            "football.RawMatchData",
            RawMatchData,
            match_center_raw,
        ),
        "football.TournamentStandings": _records(
            "football.TournamentStandings",
            TournamentStandings,
            standings,
        ),
        "predictions.ApiFootballOddsSnapshot": _records(
            "predictions.ApiFootballOddsSnapshot",
            ApiFootballOddsSnapshot,
            official_odds_snapshots,
        ),
        PUBLIC_ODDS_SECTION: _records(
            PUBLIC_ODDS_SECTION, CanonicalOddsQuote, public_quotes,
        ),
        "predictions.MagicscorePredictionSnapshot": _records(
            "predictions.MagicscorePredictionSnapshot",
            MagicscorePredictionSnapshot,
            snapshots,
        ),
        "predictions.OfficialPick": _records(
            "predictions.OfficialPick",
            OfficialPick,
            official_picks,
        ),
    }

    if prematch_v7:
        sections[PREMATCH_PREDICTION_SECTION] = _records(
            PREMATCH_PREDICTION_SECTION,
            ApiFootballPredictionSnapshot,
            prematch_predictions,
        )
        sections[PREMATCH_INJURY_SECTION] = _records(
            PREMATCH_INJURY_SECTION,
            ApiFootballInjurySnapshot,
            prematch_injuries,
        )

    # Match-window filtering must not make a verified club crest disappear.
    # Keep the fixture/prediction/raw populations unchanged.
    pfl_extra_ids = _extra_verified_pfl_logo_team_ids(now=now)

    # Product Match Center stays at 3d/14d, but club pages must retain
    # verified squads for active teams with no fixture in that small window.
    # This is strictly offline and transports only whitelisted player fields.
    active_ids = set()
    active_matches = Match.objects.filter(
        start_timestamp__gte=now - timedelta(days=90),
        start_timestamp__lte=now + timedelta(days=45),
    ).values_list("home_team_id", "away_team_id")
    for home, away in active_matches.iterator(chunk_size=1000):
        active_ids.add(home)
        active_ids.add(away)
    roster_rows = _public_roster_rows(
        matches, extra_team_ids=active_ids | pfl_extra_ids,
    )
    # Out-of-window squad teams need Team/ExternalTeamId dependencies on VPS.
    # Reuse the existing narrow, RAW-excluding dependency transfer.
    _add_verified_pfl_club_dependencies(
        sections, pfl_extra_ids | {row["team_id"] for row in roster_rows},
    )

    sections["web.TeamRoster"] = {
        "fields":["team_id","captured_at","provider","external_team_id","players"],
        "rows":roster_rows,
    }

    sections["web.TeamLogo"] = {
        "fields": PFL_LOGO_FIELDS,
        "rows": _public_pfl_logo_rows(matches, extra_team_ids=pfl_extra_ids),
    }

    # Opt-in schema v6: old VPS importer MUST reject instead of silently
    # claiming success without importing source-native JSON.
    if archive_after_id is not None:
        from provider_data.product_delivery import (
            SECTION, export_provider_batch,
        )
        sections[SECTION] = export_provider_batch(after_id=archive_after_id)

    return {
        "schema_version": (
            ARCHIVE_DELIVERY_SCHEMA_VERSION
            if archive_after_id is not None
            else PREMATCH_PRODUCT_SCHEMA_VERSION if prematch_v7
            else SCHEMA_VERSION
        ),
        "model_version": MODEL_VERSION,
        "generated_at": now,
        "window": {
            "start": window_start,
            "end": window_end,
        },
        "sections": sections,
    }



def build_live_delta_payload(
    *,
    since,
    now=None,
    past_hours=12,
    future_hours=6,
    explicit_match_ids=None,
    max_matches=2000,
):
    """Bounded compatible product payload containing live/recently changed rows.

    With explicit_match_ids, ignore the rolling time window; intended only for
    a manually validated repair, not scheduled operation. All sections keep the
    exact schema-5 structure used by the existing VPS importer.
    """
    now = now or timezone.now()
    if timezone.is_naive(since):
        raise ValueError("Live delta watermark must be timezone-aware")
    if since > now:
        raise ValueError("Live delta watermark is in the future")
    if past_hours <= 0 or future_hours < 0 or max_matches <= 0:
        raise ValueError("Invalid live delta bounds")

    window_start = now - timedelta(hours=past_hours)
    window_end = now + timedelta(hours=future_hours)
    window = Match.objects.filter(
        start_timestamp__gte=window_start,
        start_timestamp__lt=window_end,
    )
    types = (
        RawMatchData.DataType.FIXTURE,
        RawMatchData.DataType.EVENT,
        RawMatchData.DataType.STATISTICS,
        RawMatchData.DataType.LINEUPS,
    )

    if explicit_match_ids is not None:
        ids = set(explicit_match_ids)
        if not ids or len(ids) > max_matches or not all(
            isinstance(pk, int) and pk > 0 for pk in ids
        ):
            raise ValueError("Invalid manual match ID selection")
        actual = set(Match.objects.filter(pk__in=ids).values_list("pk", flat=True))
        if actual != ids:
            raise ValueError("Missing manual match IDs")
    else:
        ids = set(
            window.filter(status__in=("live", "interrupted"))
            .values_list("pk", flat=True)
        )
        ids.update(
            window.filter(updated_at__gte=since).values_list("pk", flat=True)
        )
        ids.update(
            RawMatchData.objects.filter(
                match_id__in=window.values("pk"),
                fetched_at__gte=since,
            ).filter(
                Q(provider="api_football", data_type__in=types)
                | Q(provider="promiedos", data_type=RawMatchData.DataType.STATISTICS)
                | Q(
                    data_type__in=(
                        RawMatchData.DataType.STATISTICS,
                        RawMatchData.DataType.LINEUPS,
                    ),
                    data___source__normalizer="verified_multisource_match_center_v1",
                )
                | Q(
                    provider="pfl_official",
                    data_type=RawMatchData.DataType.EVENT,
                    data___source__normalizer="verified_multisource_match_center_v1",
                    data___source__source_normalizer__in=(
                        "pfl_postmatch_timeline_v1", "pfl_postmatch_timeline_v2",
                        "pfl_postmatch_timeline_v3", "pfl_postmatch_timeline_v4", "pfl_postmatch_timeline_v5", "pfl_postmatch_timeline_v6", "pfl_postmatch_timeline_v7",
                    ),
                )
            ).values_list("match_id", flat=True)
        )
        if len(ids) > max_matches:
            raise RuntimeError(
                f"Live delta contains {len(ids)} matches; cap={max_matches}"
            )

    # A standings refresh may happen AFTER the fixture has stopped changing.
    # Include new tables even if no live match or raw row crossed the delta
    # watermark, and carry one canonical match per league as FK dependency.
    # Manual repair packets must remain scoped to explicitly selected IDs.
    # They must not silently export every updated table in the rolling window.
    standings_scope = (
        window if explicit_match_ids is None
        else Match.objects.filter(pk__in=ids)
    )
    active_pairs = standings_scope.exclude(
        season_id__isnull=True,
    ).values("tournament_id", "season_id").distinct()
    active_tournaments = {p["tournament_id"] for p in active_pairs}
    active_seasons = {p["season_id"] for p in active_pairs}
    # _records() requires a QuerySet (it calls .order_by("pk")).
    # Do not materialize this query into a list: iterate it for matching
    # fixture dependencies and reuse the QuerySet for serialization.
    updated_standings = TournamentStandings.objects.filter(
        provider="api_football",
        fetched_at__gte=since,
        fetched_at__lte=now,
        tournament_id__in=active_tournaments,
        season_id__in=active_seasons,
    ).order_by("pk")
    # Some table updates have no corresponding new fixture update; one
    # existing match is sufficient to deliver the tournament/season FK.
    for table in updated_standings:
        if not standings_scope.filter(
            tournament_id=table.tournament_id,
            season_id=table.season_id,
            pk__in=ids,
        ).exists():
            fixture_id = standings_scope.filter(
                tournament_id=table.tournament_id,
                season_id=table.season_id,
            ).order_by("-start_timestamp").values_list("pk", flat=True).first()
            if fixture_id is not None:
                ids.add(fixture_id)
    if len(ids) > max_matches:
        raise RuntimeError(
            f"Live and standings delta contains {len(ids)} matches; cap={max_matches}"
        )
    matches = Match.objects.filter(pk__in=ids)
    raw = RawMatchData.objects.filter(
        match_id__in=ids,
    ).filter(
        Q(provider="api_football", data_type__in=types)
        | Q(provider="promiedos", data_type=RawMatchData.DataType.STATISTICS)
        | Q(
            data_type__in=(
                RawMatchData.DataType.STATISTICS,
                RawMatchData.DataType.LINEUPS,
            ),
            data___source__normalizer="verified_multisource_match_center_v1",
        )
        | Q(
            provider="pfl_official",
            data_type=RawMatchData.DataType.EVENT,
            data___source__normalizer="verified_multisource_match_center_v1",
            data___source__source_normalizer__in=(
                        "pfl_postmatch_timeline_v1", "pfl_postmatch_timeline_v2",
                        "pfl_postmatch_timeline_v3", "pfl_postmatch_timeline_v4", "pfl_postmatch_timeline_v5", "pfl_postmatch_timeline_v6", "pfl_postmatch_timeline_v7",
                    ),
        )
    )
    sections = {
        label: _empty_section(label, model)
        for label, model in MODEL_ORDER
    }
    sections.update(_canonical_dependency_sections(matches))
    sections["football.RawMatchData"] = _records(
        "football.RawMatchData", RawMatchData, raw
    )
    sections["football.TournamentStandings"] = _records(
        "football.TournamentStandings", TournamentStandings, updated_standings
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "model_version": MODEL_VERSION,
        "kind": "live_delta_v1",
        "generated_at": now,
        "window": {"start": window_start, "end": window_end},
        "sections": sections,
    }


def build_product_context_payload(
    *,
    past_days=3,
    future_days=14,
    history_days=365,
    h2h_limit=5,
    now=None,
):
    now = now or timezone.now()

    window_start = now - timedelta(days=past_days)
    window_end = now + timedelta(days=future_days)

    product_matches = Match.objects.filter(
        start_timestamp__gte=window_start,
        start_timestamp__lt=window_end,
    )

    product_pair_rows = list(
        product_matches.values_list(
            "home_team_id",
            "away_team_id",
        )
    )
    product_team_ids = {
        team_id
        for pair in product_pair_rows
        for team_id in pair
        if team_id is not None
    }
    product_pairs = {
        tuple(sorted(pair))
        for pair in product_pair_rows
        if None not in pair
    }

    history_start = now - timedelta(days=history_days)
    history_match_ids = set(
        Match.objects.filter(
            Q(home_team_id__in=product_team_ids)
            | Q(away_team_id__in=product_team_ids),
            start_timestamp__gte=history_start,
            start_timestamp__lt=now,
            status="finished",
        ).values_list("pk", flat=True)
    )

    # One bounded-cohort query avoids an unrestricted query per product
    # match. We scan finished meetings between current product teams once,
    # deduplicate orientation in Python, and stop retaining rows after the
    # newest h2h_limit meetings for each distinct current pair.
    h2h_match_ids = set()
    h2h_counts = {
        pair: 0
        for pair in product_pairs
    }

    if h2h_limit > 0 and product_pairs:
        h2h_candidates = (
            Match.objects
            .filter(
                home_team_id__in=product_team_ids,
                away_team_id__in=product_team_ids,
                start_timestamp__lt=now,
                status="finished",
            )
            .order_by("-start_timestamp", "-pk")
            .values_list(
                "pk",
                "home_team_id",
                "away_team_id",
            )
        )

        remaining_pairs = len(product_pairs)

        for match_id, home_id, away_id in (
            h2h_candidates.iterator(chunk_size=2000)
        ):
            pair = tuple(sorted((home_id, away_id)))

            if pair not in h2h_counts:
                continue

            if h2h_counts[pair] >= h2h_limit:
                continue

            h2h_match_ids.add(match_id)
            h2h_counts[pair] += 1

            if h2h_counts[pair] == h2h_limit:
                remaining_pairs -= 1

                if remaining_pairs == 0:
                    break

    context_match_ids = history_match_ids | h2h_match_ids
    context_matches = Match.objects.filter(
        pk__in=context_match_ids
    )

    sections = {
        **_canonical_dependency_sections(context_matches),
        "football.RawMatchData": _empty_section(
            "football.RawMatchData",
            RawMatchData,
        ),
        "football.TournamentStandings": _empty_section(
            "football.TournamentStandings",
            TournamentStandings,
        ),
        "predictions.ApiFootballOddsSnapshot": _empty_section(
            "predictions.ApiFootballOddsSnapshot",
            ApiFootballOddsSnapshot,
        ),
        "predictions.MagicscorePredictionSnapshot": _empty_section(
            "predictions.MagicscorePredictionSnapshot",
            MagicscorePredictionSnapshot,
        ),
        "predictions.OfficialPick": _empty_section(
            "predictions.OfficialPick",
            OfficialPick,
        ),
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "model_version": MODEL_VERSION,
        "generated_at": now,
        "window": {
            "start": window_start,
            "end": window_end,
        },
        "context": {
            "product_team_count": len(product_team_ids),
            "product_pair_count": len(product_pairs),
            "team_history_match_count": len(history_match_ids),
            "h2h_match_count": len(h2h_match_ids),
            "deep_h2h_only_match_count": len(
                h2h_match_ids - history_match_ids
            ),
        },
        "sections": sections,
    }


def build_provider_archive_delta_payload(*, after_id, now=None,
                                         player_only=False, career_only=False,
                                         provider_slug=None):
    """Lightweight source-native batch through the existing Product Sync importer.

    No canonical match/roster export, no provider HTTP, schema v6 only.
    """
    from provider_data.product_delivery import SECTION, export_provider_batch

    return {
        "schema_version": ARCHIVE_DELIVERY_SCHEMA_VERSION,
        "model_version": MODEL_VERSION,
        "kind": "provider_archive_delta_v1",
        "generated_at": now or timezone.now(),
        "sections": {
            SECTION: export_provider_batch(after_id=after_id,
                                           player_only=player_only,
                                           career_only=career_only,
                                           provider_slug=provider_slug),
        },
    }


def write_product_payload(payload, output_path):
    output = Path(output_path)
    output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temporary = output.with_name(
        output.name + ".tmp"
    )

    with gzip.open(
        temporary,
        "wt",
        encoding="utf-8",
    ) as handle:
        json.dump(
            payload,
            handle,
            cls=ProductSyncJSONEncoder,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    os.replace(temporary, output)


def read_product_payload(input_path):
    with gzip.open(
        input_path,
        "rt",
        encoding="utf-8",
    ) as handle:
        payload = json.load(handle)

    if payload.get("schema_version") not in (
        SCHEMA_VERSION,
        ARCHIVE_DELIVERY_SCHEMA_VERSION,
        PREMATCH_PRODUCT_SCHEMA_VERSION,
    ):
        raise RuntimeError(
            "Unsupported product sync schema version"
        )
    if (payload.get("schema_version") == ARCHIVE_DELIVERY_SCHEMA_VERSION
            and "provider_data.ProductEntity" not in payload.get("sections", {})):
        raise RuntimeError("Archive delivery schema requires provider entity section")
    prematch_sections = {
        PREMATCH_PREDICTION_SECTION,
        PREMATCH_INJURY_SECTION,
    }
    present_prematch = prematch_sections & set(payload.get("sections", {}))
    if payload.get("schema_version") == PREMATCH_PRODUCT_SCHEMA_VERSION:
        if present_prematch != prematch_sections:
            raise RuntimeError("Schema v7 requires both prematch sections")
    elif present_prematch:
        raise RuntimeError("Prematch sections require schema v7")

    if payload.get("model_version") != MODEL_VERSION:
        raise RuntimeError(
            "Unexpected Magicscore model version"
        )

    return payload


def _coerce_row(model, row):
    field_map = {
        field.attname: field
        for field in model._meta.concrete_fields
    }

    result = {}

    for key, value in row.items():
        field = field_map[key]

        if value is None:
            result[key] = None
        else:
            result[key] = field.to_python(value)

    return result


def _sync_section(
    *,
    label,
    model,
    section,
):
    expected_fields = _field_names(
        label,
        model,
    )

    if section.get("fields") != expected_fields:
        raise RuntimeError(
            f"Schema mismatch for {label}"
        )

    rows = section.get("rows", [])

    pk_attname = model._meta.pk.attname

    ids = [
        row[pk_attname]
        for row in rows
    ]

    if len(ids) != len(set(ids)):
        raise RuntimeError(
            f"Duplicate primary keys in {label}"
        )

    existing = model.objects.in_bulk(ids)

    field_map = {
        field.attname: field
        for field in model._meta.concrete_fields
    }

    creates = []
    create_rows = []
    updates = []
    update_field_names = set()

    immutable = set()

    if model is MagicscorePredictionSnapshot:
        immutable = set(
            MagicscorePredictionSnapshot.PREDICTION_FIELDS
        )
    elif model is CanonicalOddsQuote:
        immutable = set(_field_names(PUBLIC_ODDS_SECTION, CanonicalOddsQuote)) - {"id"}
    elif model in (ApiFootballPredictionSnapshot, ApiFootballInjurySnapshot):
        label = (
            PREMATCH_PREDICTION_SECTION
            if model is ApiFootballPredictionSnapshot
            else PREMATCH_INJURY_SECTION
        )
        immutable = set(_field_names(label, model)) - {"id"}

    for raw_row in rows:
        row = _coerce_row(
            model,
            raw_row,
        )

        pk = row[pk_attname]
        current = existing.get(pk)

        if current is None:
            creates.append(
                model(**row)
            )
            create_rows.append(row)
            continue

        # MAGICSCORE_LIVE_DELTA_V1: never regress match or RAW freshness.
        freshness_field = (
            "updated_at" if model is Match
            else "fetched_at" if model in (RawMatchData, TournamentStandings)
            else None
        )
        if freshness_field is not None:
            incoming_at = row.get(freshness_field)
            stored_at = getattr(current, freshness_field)
            if incoming_at is None:
                raise RuntimeError(
                    f"Missing {freshness_field} in incoming {label} row {pk}"
                )
            if stored_at is not None and incoming_at < stored_at:
                continue

        changed = []

        for attname, value in row.items():
            if attname == pk_attname:
                continue

            if getattr(current, attname) != value:
                changed.append(attname)

        if not changed:
            continue

        if immutable:
            illegal = sorted(
                set(changed) & immutable
            )

            if illegal:
                raise RuntimeError(
                    "Immutable prediction drift "
                    f"for snapshot {pk}: "
                    + ", ".join(illegal)
                )

        for attname in changed:
            setattr(
                current,
                attname,
                row[attname],
            )

            update_field_names.add(
                field_map[attname].name
            )

        updates.append(current)

    if creates:
        model.objects.bulk_create(
            creates,
            batch_size=500,
        )

        # bulk_create applies auto_now/auto_now_add and would otherwise
        # replace source timestamps with import time. Restore those values
        # so importing the same additive payload again is a true no-op.
        managed_timestamp_fields = [
            field
            for field in model._meta.concrete_fields
            if getattr(field, "auto_now", False)
            or getattr(field, "auto_now_add", False)
        ]

        if managed_timestamp_fields:
            for instance, row in zip(creates, create_rows):
                for field in managed_timestamp_fields:
                    setattr(
                        instance,
                        field.attname,
                        row[field.attname],
                    )

            model.objects.bulk_update(
                creates,
                fields=[
                    field.name
                    for field in managed_timestamp_fields
                ],
                batch_size=500,
            )

    if updates:
        model.objects.bulk_update(
            updates,
            fields=sorted(update_field_names),
            batch_size=500,
        )

    return {
        "source": len(rows),
        "created": len(creates),
        "updated": len(updates),
        "unchanged": (
            len(rows)
            - len(creates)
            - len(updates)
        ),
    }


def _reset_sequences():
    models = [
        model
        for _, model in MODEL_ORDER
    ] + [CanonicalOddsQuote]

    statements = (
        connection.ops.sequence_reset_sql(
            no_style(),
            models,
        )
    )

    with connection.cursor() as cursor:
        for statement in statements:
            cursor.execute(statement)



def _lock_product_import_transaction():
    """Serialize full, context and live-delta writers on PostgreSQL."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [834710192])


def _import_live_clock(section):
    """Update only fresh live minutes, never full provider raw or terminal matches."""
    if section is None:
        return {"source": 0, "created": 0, "updated": 0, "unchanged": 0}
    if not isinstance(section, dict) or section.get("fields") != LIVE_CLOCK_FIELDS:
        raise RuntimeError("Unsupported LIVE clock section")
    rows = section.get("rows")
    if not isinstance(rows, list) or len(rows) > 10000:
        raise RuntimeError("Invalid LIVE clock rows")
    ids = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != set(LIVE_CLOCK_FIELDS):
            raise RuntimeError("Malformed LIVE clock row")
        pk = row["match_id"]
        if type(pk) is not int or pk <= 0:
            raise RuntimeError("Invalid LIVE clock match ID")
        ids.append(pk)
    if len(ids) != len(set(ids)):
        raise RuntimeError("Duplicate LIVE clock match IDs")

    from django.utils.dateparse import parse_datetime

    existing = Match.objects.in_bulk(ids)
    updates = []
    for row in rows:
        at = row["updated_at"]
        if isinstance(at, str):
            at = parse_datetime(at)
        if at is None or timezone.is_naive(at):
            raise RuntimeError("Invalid LIVE clock timestamp")
        minute = row["elapsed"]
        if type(minute) is not int or not 0 <= minute <= 150:
            raise RuntimeError("Invalid LIVE clock minute")
        short = row["short"]
        if not isinstance(short, str) or short not in (LIVE_CLOCK_STATUSES | {""}):
            raise RuntimeError("Invalid LIVE clock status")
        match = existing.get(row["match_id"])
        if match is None or (match.status or "").lower() != "live":
            continue
        if match.updated_at is not None and at < match.updated_at:
            continue
        raw = dict(match.raw_data) if isinstance(match.raw_data, dict) else {}
        api = raw.get("api_football") or {}
        api = dict(api) if isinstance(api, dict) else {}
        fixture = api.get("fixture") or {}
        fixture = dict(fixture) if isinstance(fixture, dict) else {}
        status = fixture.get("status") or {}
        status = dict(status) if isinstance(status, dict) else {}
        status["elapsed"] = minute
        if short:
            status["short"] = short
        fixture["status"] = status
        api["fixture"] = fixture
        raw["api_football"] = api
        if raw == match.raw_data:
            continue
        match.raw_data = raw
        updates.append(match)

    if updates:
        Match.objects.bulk_update(updates, ["raw_data"], batch_size=500)
    return {
        "source": len(rows),
        "created": 0,
        "updated": len(updates),
        "unchanged": len(rows) - len(updates),
    }


def import_product_payload(
    payload,
    *,
    dry_run=False,
):
    sections = payload.get(
        "sections",
        {},
    )
    schema_version = payload.get("schema_version")
    prematch_sections = {
        PREMATCH_PREDICTION_SECTION,
        PREMATCH_INJURY_SECTION,
    }
    present_prematch = prematch_sections & set(sections)
    if schema_version == PREMATCH_PRODUCT_SCHEMA_VERSION:
        if present_prematch != prematch_sections:
            raise RuntimeError("Schema v7 requires both prematch sections")
    elif present_prematch:
        raise RuntimeError("Prematch sections require schema v7")

    if (payload.get("schema_version") == ARCHIVE_DELIVERY_SCHEMA_VERSION
            and "provider_data.ProductEntity" not in sections):
        raise RuntimeError("Archive provider section required for schema v6")

    if payload.get("kind") == "provider_archive_delta_v1":
        from provider_data.product_delivery import SECTION, import_provider_batch
        if (payload.get("schema_version") != ARCHIVE_DELIVERY_SCHEMA_VERSION
                or set(sections) != {SECTION}):
            raise RuntimeError("Invalid provider-only Product Sync envelope")
        with transaction.atomic():
            _lock_product_import_transaction()
            result = import_provider_batch(sections[SECTION])
            if dry_run:
                transaction.set_rollback(True)
        return {SECTION: result}

    results = {}

    with transaction.atomic():
        _lock_product_import_transaction()
        for label, model in MODEL_ORDER:
            if label not in sections:
                raise RuntimeError(
                    f"Missing section: {label}"
                )

            results[label] = _sync_section(
                label=label,
                model=model,
                section=sections[label],
            )

        # Optional for backwards compatibility with the existing local
        # collector release. Never block regular match/lineup product sync.
        if PUBLIC_ODDS_SECTION in sections:
            results[PUBLIC_ODDS_SECTION] = _sync_section(
                label=PUBLIC_ODDS_SECTION,
                model=CanonicalOddsQuote,
                section=sections[PUBLIC_ODDS_SECTION],
            )

        # Additive optional sections keep older release payloads/importers
        # compatible. These models are source context only and have no path to
        # MagicscorePredictionSnapshot, OfficialPick or Telegram delivery.
        for label, model in (
            (PREMATCH_PREDICTION_SECTION, ApiFootballPredictionSnapshot),
            (PREMATCH_INJURY_SECTION, ApiFootballInjurySnapshot),
        ):
            if label in sections:
                results[label] = _sync_section(
                    label=label, model=model, section=sections[label],
                )

        if schema_version == PREMATCH_PRODUCT_SCHEMA_VERSION:
            prediction_result = results[PREMATCH_PREDICTION_SECTION]
            injury_result = results[PREMATCH_INJURY_SECTION]
            results[PREMATCH_ACK_LABEL] = {
                "source": prediction_result["source"] + injury_result["source"],
                "created": prediction_result["created"] + injury_result["created"],
                "updated": prediction_result["updated"] + injury_result["updated"],
                "unchanged": prediction_result["unchanged"] + injury_result["unchanged"],
                "schema_version": PREMATCH_PRODUCT_SCHEMA_VERSION,
                "prediction_source": prediction_result["source"],
                "injury_source": injury_result["source"],
                "status": "dry_run" if dry_run else "success",
            }

        results["web.TeamRoster"] = _import_public_rosters(
            sections.get("web.TeamRoster")
        )
        results["web.TeamLogo"] = _import_public_pfl_logos(
            sections.get("web.TeamLogo")
        )
        results["web.LiveClock"] = _import_live_clock(
            sections.get("web.LiveClock")
        )
        # Import native provider JSON within this SAME product transaction:
        # any validation error rolls back canonical and archive projections.
        if "provider_data.ProductEntity" in sections:
            from provider_data.product_delivery import (
                SECTION, import_provider_batch,
            )
            results[SECTION] = import_provider_batch(sections[SECTION])
        _reset_sequences()

        if dry_run:
            transaction.set_rollback(True)

    return results
