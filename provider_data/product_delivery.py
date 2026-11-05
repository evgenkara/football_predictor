"""Offline source-native archive -> existing Product Sync v5 extension.

No provider HTTP. Export is a bounded cursor page; import is idempotent and
monotonic. The web DB stores latest JSON per provider/entity/endpoint.
The collector DB retains original immutable HTTP history indefinitely.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timezone as utc

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from provider_data.product_models import ProviderProductEntity


SECTION = "provider_data.ProductEntity"
FIELDS = [
    "identity_hash", "provider_slug", "entity_type", "external_id",
    "source_endpoint", "source_pointer",
    "source_observation_id", "source_receipt_id",
    "observed_at", "raw_sha256", "data", "data_sha256",
    "canonical_model", "canonical_id",
]
FIRST_DATE = date(2026, 10, 1)
MAX_ROWS = 300
MAX_BYTES = 12_000_000

# Equal independent delivery lanes. Zero rows is an honest empty lane,
# not a reason to spend HTTP or force a guessed provider identity.
M2_SOURCES = (
    "api_football", "bsd_football", "goal_api",
    "jleague_official", "promiedos", "pfl_official",
    "beton_altenar", "the_odds_api", "propline",
)


def data_sha256(data):
    return hashlib.sha256(json.dumps(
        data, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def identity_hash(slug, kind, native_id, endpoint, data=None):
    """Stable native identity plus temporal scope for season/fixture facts.

    Profiles and full transfer histories remain latest-by-ID. Season
    statistics and single-fixture injury records must NOT overwrite other
    seasons/fixtures on the web database. Derive scope only from complete
    saved native JSON, so the importer verifies the same hash offline.
    """
    parts = [slug, kind, str(native_id), endpoint]
    if slug == "api_football" and isinstance(data, dict):
        if kind == "player" and endpoint == "/players":
            scopes = set()
            for stat in data.get("statistics") or []:
                if not isinstance(stat, dict):
                    continue
                league = stat.get("league") or {}
                team = stat.get("team") or {}
                if not isinstance(league, dict) or not isinstance(team, dict):
                    continue
                season = league.get("season")
                if (type(season) is int and 1900 <= season <= 2100
                        and str(league.get("id") or "").isdigit()
                        and str(team.get("id") or "").isdigit()):
                    scopes.add((season, str(league["id"]), str(team["id"])))
            if scopes:
                parts.append(["season_club_v1", sorted(scopes)])
        elif kind == "sidelined" and endpoint == "/sidelined":
            # Each absence is its own provider-native fact. Without scope,
            # the next /sidelined response overwrites all older periods in
            # ProviderProductEntity for this same person.
            start, end, reason = (
                data.get("start"), data.get("end"), data.get("type")
            )
            if isinstance(start, str) and start.strip():
                parts.append([
                    "absence_v1", start.strip(),
                    end.strip() if isinstance(end, str) else "",
                    reason.strip() if isinstance(reason, str) else "",
                ])
        elif kind == "injury" and endpoint == "/injuries":
            fixture = data.get("fixture")
            fid = fixture.get("id") if isinstance(fixture, dict) else None
            if str(fid or "").isdigit() and int(fid) > 0:
                parts.append(["fixture_v1", str(fid)])
    raw = json.dumps(
        parts, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _confirmed_identity(obs):
    """Only exact previously accepted provider links; no fuzzy name pairing."""
    from provider_data.models import (
        ProviderEntityLink, ProviderMatchLink,
    )
    from django.contrib.contenttypes.models import ContentType

    if obs.entity_type in {
        "match", "match_event", "match_statistics",
        "match_lineups", "match_players",
    }:
        match = ProviderMatchLink.objects.filter(
            provider_id=obs.provider_id,
            external_match_id=obs.external_id,
            is_verified=True, is_safe=True,
        ).values_list("match_id", flat=True).first()
        if match:
            return "football.match", match

    link = ProviderEntityLink.objects.filter(
        provider_id=obs.provider_id,
        entity_type=obs.entity_type,
        external_id=obs.external_id,
        is_verified=True,
        decision="accepted",
        canonical_object_id__isnull=False,
        canonical_content_type__isnull=False,
    ).select_related("canonical_content_type").first()
    if not link:
        return "", None
    ct = link.canonical_content_type
    if (ct.app_label, ct.model) not in {
        ("football", "match"), ("football", "team"),
        ("football", "tournament"), ("football", "season"),
    }:
        return "", None
    return f"{ct.app_label}.{ct.model}", link.canonical_object_id


def export_provider_batch(*, after_id, limit=MAX_ROWS,
                          max_bytes=MAX_BYTES, player_only=False,
                          career_only=False, provider_slug=None):
    """Read the next source observation IDs in order; no stored cursor side effects.

    The caller persists the through_id only after the remote Product Sync
    importer acknowledges success. A retry re-exports exactly the same range.
    """
    from provider_data.archive_models import ProviderArchiveEntityObservation

    if type(after_id) is not int or after_id < 0:
        raise ValueError("Archive cursor must be a nonnegative integer")
    if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
        raise ValueError("Archive row limit out of bounds")
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_BYTES:
        raise ValueError("Archive payload limit out of bounds")
    if type(player_only) is not bool or type(career_only) is not bool:
        raise ValueError("Stream selectors must be boolean")
    if player_only and career_only:
        raise ValueError("Player and career cursors must be independent")
    if provider_slug is not None and (
        type(provider_slug) is not str or provider_slug not in M2_SOURCES
        or player_only or career_only
    ):
        raise ValueError("M2 source selector must be one known independent provider")

    # General transport starts in October, but the offline player-card
    # reindex may create NEW observation IDs from September fixture/squad
    # receipts. Let those native player cards enter the existing cursor
    # stream irrespective of source date. Every fixture-derived card still
    # passes the verified current/previous season identity gate below.
    from django.db.models import Q

    eligible_player_card = Q(
        provider__slug="api_football",
        entity_type="player",
        receipt__endpoint__in=(
            "/players/squads", "/fixtures/lineups", "/fixtures/players",
        ),
    )
    # For eight non-API-Football M2 lanes, the September player-card
    # exception is logically impossible. Do not make PostgreSQL plan its
    # provider/receipt OR-join while searching a source-specific cursor.
    # A timezone-aware boundary is equivalent to __date__gte in the active
    # Django timezone, but remains usable as a plain timestamp predicate.
    if provider_slug is not None and provider_slug != "api_football":
        first_in_timezone = timezone.make_aware(
            datetime.combine(FIRST_DATE, time.min),
            timezone.get_current_timezone(),
        )
        date_scope = Q(observed_at__gte=first_in_timezone)
    elif career_only:
        date_scope = Q()
    else:
        # Preserve the pre-October API-Football player-card exception and all
        # existing generic/priority delivery behavior exactly as published.
        date_scope = (
            Q(observed_at__date__gte=FIRST_DATE) | eligible_player_card
        )
    queryset = (
        ProviderArchiveEntityObservation.objects
        .filter(
            date_scope,
            id__gt=after_id,
            receipt__http_status__gte=200, receipt__http_status__lt=300,
        )
        .select_related("provider", "receipt")
        .order_by("id")
    )
    if provider_slug is not None:
        queryset = queryset.filter(provider__slug=provider_slug)
    if career_only:
        # A third, strictly narrower monotonic cursor lets genuinely saved
        # pre-2025 player seasons and full /players/teams memberships reach
        # Player Center immediately, even if the ordinary player cursor is
        # months behind. The importer stays unchanged and idempotent.
        # Native receipt season is mandatory: never mistake contemporary
        # match-derived cards or 2025+ season snapshots for old career data.
        old_seasons = list(range(1900, 2025))
        queryset = queryset.filter(provider__slug="api_football").filter(
            Q(entity_type="player_team_history",
              receipt__endpoint="/players/teams")
            | Q(entity_type="player", receipt__endpoint="/players",
                receipt__params__season__in=(
                    old_seasons + [str(y) for y in old_seasons]
                ))
            | Q(entity_type="team", receipt__endpoint="/teams",
                receipt__params__has_key="id",
                receipt__task__resource_kind="player_team_classification")
        )
    if player_only:
        # Independent priority cursor: full archive can be millions of
        # observations behind; deliver current player careers without
        # skipping those source IDs in the main monotonic cursor.
        queryset = queryset.filter(
            provider__slug="api_football",
        ).filter(
            Q(entity_type__in=(
                "player", "player_team_history", "transfer_history",
                "injury", "sidelined", "player_trophies",
            ))
            | Q(
                entity_type="team", receipt__endpoint="/teams",
                receipt__params__has_key="id",
            )
        )
    items = list(queryset[:limit + 1])
    scanned = items[:limit]
    from provider_data.publication_policy import (
        PUBLIC_MATCH_KINDS, eligible_native_matches,
    )
    # Fixture-backed minimal player cards are safe only when the source
    # fixture itself has an exact verified match link in a public season.
    # Never publish a player ID from unmatched or historical XI receipts.
    from types import SimpleNamespace
    fixture_player_pairs = {}
    fixture_player_probes = []
    for obs in scanned:
        if (obs.entity_type != "player"
                or obs.receipt.endpoint not in
                ("/fixtures/lineups", "/fixtures/players")):
            continue
        data = obs.data
        params = obs.receipt.params
        fixture = data.get("fixture_id") if isinstance(data, dict) else None
        if (type(fixture) is not int or fixture <= 0
                or not isinstance(params, dict)
                or str(params.get("fixture") or "") != str(fixture)):
            continue
        key = (obs.provider_id, str(fixture))
        fixture_player_pairs[obs.pk] = key
        fixture_player_probes.append(SimpleNamespace(
            provider_id=obs.provider_id, external_id=str(fixture),
            entity_type="match_lineups",
        ))
    published_pairs = eligible_native_matches(
        scanned + fixture_player_probes
    )
    rows, total_bytes, skipped_count = [], 0, 0
    # Advance the cursor over filtered historical match observations, too.
    # Otherwise 100% filtered pages can never catch up with the archive.
    through_id = after_id
    for obs in scanned:
        # Only the exact single native team lookup is trustworthy as a
        # fast-tracked classification. Reject malformed or mismatched rows;
        # normal team catalogues remain on the general archive cursor.
        if ((player_only or career_only) and obs.entity_type == "team"
                and obs.receipt.endpoint == "/teams"):
            params = obs.receipt.params
            team = obs.data.get("team") if isinstance(obs.data, dict) else None
            if (
                not isinstance(params, dict)
                or str(params.get("id") or "") != obs.external_id
                or not isinstance(team, dict)
                or str(team.get("id") or "") != obs.external_id
                or type(team.get("national")) is not bool
            ):
                skipped_count += 1
                through_id = obs.pk
                continue
        if (
            (obs.entity_type in PUBLIC_MATCH_KINDS
             and (obs.provider_id, obs.external_id) not in published_pairs)
            or (obs.entity_type == "player" and obs.receipt.endpoint in
                ("/fixtures/lineups", "/fixtures/players")
                and fixture_player_pairs.get(obs.pk) not in published_pairs)
        ):
            skipped_count += 1
            through_id = obs.pk
            continue
        model, canonical_id = _confirmed_identity(obs)
        row = {
            "identity_hash": identity_hash(
                obs.provider.slug, obs.entity_type, obs.external_id,
                obs.receipt.endpoint, data=obs.data,
            ),
            "provider_slug": obs.provider.slug,
            "entity_type": obs.entity_type,
            "external_id": obs.external_id,
            "source_endpoint": obs.receipt.endpoint,
            "source_pointer": obs.source_pointer,
            "source_observation_id": obs.pk,
            "source_receipt_id": obs.receipt_id,
            "observed_at": obs.observed_at.isoformat(),
            "raw_sha256": obs.receipt.raw_sha256,
            "data": obs.data,
            "data_sha256": data_sha256(obs.data),
            "canonical_model": model,
            "canonical_id": canonical_id,
        }
        row_size = len(json.dumps(
            row, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8"))
        if total_bytes + row_size > max_bytes:
            if not rows:
                raise RuntimeError(
                    f"Archive observation {obs.pk} exceeds delivery max_bytes"
                )
            break
        total_bytes += row_size
        rows.append(row)
        through_id = obs.pk

    return {
        "fields": FIELDS,
        "after_id": after_id,
        "through_id": through_id,
        "has_more": bool(
            len(items) > limit
            or (scanned and through_id < scanned[-1].pk)
        ),
        "skipped_count": skipped_count,
        "rows": rows,
    }



def _verified_shape_of_early_player_card(row):
    """Allow legacy-dated source-native player cards, not old match history.

    This importer cannot resolve local collector-side fixture links, so the
    exporter remains responsible for exact safe fixture + season checks.
    At import time, require a matching native player identity and a precise
    saved per-player pointer from the documented API-Football endpoints.
    All other pre-October observations retain the original hard cutoff.
    """
    import re

    if (row["provider_slug"] != "api_football"
            or row["entity_type"] != "player"
            or row["canonical_model"] or row["canonical_id"] is not None):
        return False

    endpoint = row["source_endpoint"]
    player_id = row["external_id"]
    data = row["data"]

    if endpoint == "/players/squads":
        person = data
        pointer = r"/response/[0-9]+/players/[0-9]+"
    elif endpoint in ("/fixtures/lineups", "/fixtures/players"):
        person = data.get("player")
        fixture_id = data.get("fixture_id")
        if type(fixture_id) is not int or fixture_id <= 0:
            return False
        pointer = (
            r"/response/[0-9]+/(startXI|substitutes)/[0-9]+"
            if endpoint == "/fixtures/lineups" else
            r"/response/[0-9]+/players/[0-9]+"
        )
    else:
        return False

    return (
        isinstance(person, dict)
        and type(person.get("id")) is int
        and person["id"] > 0
        and str(person["id"]) == player_id
        and isinstance(person.get("name"), str)
        and bool(person["name"].strip())
        and len(person["name"]) <= 160
        and re.fullmatch(pointer, row["source_pointer"]) is not None
    )

def _verified_shape_of_early_career(row):
    """Narrow pre-October exception for exact API-Football career evidence.

    Never admit historical fixture data, other providers or unscoped player
    cards. The exporter separately restricts this to its career-only lane.
    """
    if (row["provider_slug"] != "api_football"
            or row["canonical_model"] or row["canonical_id"] is not None):
        return False
    data, native = row["data"], row["external_id"]
    if not isinstance(data, dict) or not str(native).isdigit():
        return False
    if (row["entity_type"] == "player_team_history"
            and row["source_endpoint"] == "/players/teams"):
        return (str(data.get("player_id")) == native
                and isinstance(data.get("teams"), list))
    if (row["entity_type"] == "player"
            and row["source_endpoint"] == "/players"):
        person = data.get("player")
        stats = data.get("statistics")
        return (isinstance(person, dict)
                and str(person.get("id")) == native
                and isinstance(stats, list)
                and bool(stats)
                and all(
                    isinstance(item, dict)
                    and isinstance(item.get("league"), dict)
                    and type(item["league"].get("season")) is int
                    and 1900 <= item["league"]["season"] < 2025
                    for item in stats
                ))
    if row["entity_type"] == "team" and row["source_endpoint"] == "/teams":
        team = data.get("team")
        return (isinstance(team, dict)
                and str(team.get("id")) == native
                and type(team.get("national")) is bool)
    return False


def _validate(section):
    if section is None:
        return None
    if not isinstance(section, dict) or section.get("fields") != FIELDS:
        raise RuntimeError("Invalid provider product section schema")
    after_id = section.get("after_id")
    through_id = section.get("through_id")
    rows = section.get("rows")
    if (type(after_id) is not int or after_id < 0
            or type(through_id) is not int or through_id < after_id
            or not isinstance(rows, list) or len(rows) > MAX_ROWS):
        raise RuntimeError("Invalid provider product cursor/size")
    skipped_count = section.get("skipped_count", 0)
    if (type(skipped_count) is not int
            or skipped_count < 0 or skipped_count > MAX_ROWS
            or skipped_count + len(rows) > MAX_ROWS):
        raise RuntimeError("Invalid provider publication skip count")
    if not rows and through_id != after_id and skipped_count == 0:
        raise RuntimeError("Empty provider section advanced cursor")
    if skipped_count and through_id <= after_id:
        raise RuntimeError("Skipped observations did not advance cursor")
    if rows and (rows[-1].get("source_observation_id", 0) > through_id
                 or (skipped_count == 0
                     and rows[-1]["source_observation_id"] != through_id)):
        raise RuntimeError("Unacknowledged provider cursor range")

    result, last_id = {}, after_id
    size = 0
    for row in rows:
        if not isinstance(row, dict) or set(row) != set(FIELDS):
            raise RuntimeError("Malformed provider product row")
        for name, max_length in (
            ("identity_hash", 64), ("provider_slug", 64),
            ("entity_type", 40), ("external_id", 128),
            ("source_endpoint", 500), ("source_pointer", 255),
            ("canonical_model", 80), ("raw_sha256", 64),
            ("data_sha256", 64),
        ):
            if not isinstance(row[name], str) or len(row[name]) > max_length:
                raise RuntimeError("Invalid provider field " + name)
        if not all(row[n] for n in (
            "identity_hash", "provider_slug", "entity_type", "external_id",
            "source_endpoint", "raw_sha256",
        )):
            raise RuntimeError("Missing provider-native identity")
        if (len(row["identity_hash"]) != 64
                or row["identity_hash"] != identity_hash(
                    row["provider_slug"], row["entity_type"],
                    row["external_id"], row["source_endpoint"],
                    data=row["data"],
                )):
            raise RuntimeError("Provider entity identity checksum mismatch")
        try:
            int(row["raw_sha256"], 16)
        except ValueError as exc:
            raise RuntimeError("Invalid source hash") from exc
        if len(row["raw_sha256"]) != 64:
            raise RuntimeError("Invalid source hash length")
        oid, rid = row["source_observation_id"], row["source_receipt_id"]
        if (type(oid) is not int or oid <= last_id
                or type(rid) is not int or rid <= 0
                or oid > through_id):
            raise RuntimeError("Out-of-order provider observation IDs")
        last_id = oid
        if not isinstance(row["data"], dict):
            raise RuntimeError("Provider source-native JSON must be an object")
        if row["data_sha256"] != data_sha256(row["data"]):
            raise RuntimeError("Provider JSON was modified during delivery")
        if row["canonical_model"]:
            if row["canonical_model"] not in (
                "football.match", "football.team", "football.tournament",
                "football.season",
            ) or type(row["canonical_id"]) is not int or row["canonical_id"] <= 0:
                raise RuntimeError("Untrusted canonical linkage")
        elif row["canonical_id"] is not None:
            raise RuntimeError("Unverified canonical ID")
        when = parse_datetime(row["observed_at"])
        if when is None or timezone.is_naive(when):
            raise RuntimeError("Invalid provider receipt observation time")
        if (when.astimezone(utc.utc).date() < FIRST_DATE
                and not _verified_shape_of_early_player_card(row)
                and not _verified_shape_of_early_career(row)):
            raise RuntimeError("Provider observation predates October 1")
        size += len(json.dumps(
            row, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8"))
        if size > MAX_BYTES:
            raise RuntimeError("Provider delivery exceeds byte budget")
        result[row["identity_hash"]] = (row, when)
    return result


def import_provider_batch(section):
    """VPS local DB only. Caller holds main Product Sync transaction/lock."""
    validated = _validate(section)
    if validated is None:
        return {"source": 0, "created": 0, "updated": 0, "unchanged": 0,
                "through_id": None}

    # A batch may include several snapshots of one entity. Latest wins.
    hashes = list(validated)
    existing = {
        obj.identity_hash: obj
        for obj in ProviderProductEntity.objects.select_for_update().filter(
            identity_hash__in=hashes,
        )
    }
    creates, changes = [], []
    for key, (row, when) in validated.items():
        attrs = {
            name: row[name] for name in FIELDS
            if name not in ("identity_hash", "observed_at", "data_sha256")
        }
        attrs["observed_at"] = when
        old = existing.get(key)
        if old is None:
            creates.append(ProviderProductEntity(identity_hash=key, **attrs))
            continue
        if (
            old.observed_at, old.source_observation_id,
        ) >= (when, row["source_observation_id"]):
            continue
        for name, value in attrs.items():
            setattr(old, name, value)
        changes.append(old)

    if creates:
        ProviderProductEntity.objects.bulk_create(creates, batch_size=100)
    if changes:
        ProviderProductEntity.objects.bulk_update(
            changes, fields=[
                f for f in FIELDS if f not in ("identity_hash", "data_sha256")
            ], batch_size=100,
        )
    count = len(section["rows"])
    return {
        "source": count,
        "created": len(creates),
        "updated": len(changes),
        "unchanged": count - len(creates) - len(changes),
        "through_id": section["through_id"],
    }
