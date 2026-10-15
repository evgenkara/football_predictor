"""Display-safe details from already-delivered provider-native product JSON.

Requires VERIFIED local canonical linkage, then rechecks the matching native
source ID inside the data. Never calls a provider, matches by name, downloads
photos, or alters model/pick serving.
"""
from __future__ import annotations

from provider_data.product_models import ProviderProductEntity


def _latest_verified(*, model, pk, kind, provider, endpoint):
    return (
        ProviderProductEntity.objects.filter(
            canonical_model=model, canonical_id=pk,
            provider_slug=provider, entity_type=kind,
            source_endpoint=endpoint,
        )
        .order_by("-observed_at", "-source_observation_id")
        .first()
    )


def team_stadium(team):
    """Public stadium fields only, sourced from verified API-Football team."""
    obj = _latest_verified(
        model="football.team", pk=team.pk, kind="team",
        provider="api_football", endpoint="/teams",
    )
    if obj is None:
        # The canonical ExternalTeamId map already powers official badges
        # and logos on the VPS. Reuse that exact identity when the archive
        # shipment predates a separate ProviderEntityLink acceptance.
        from football.models import ExternalTeamId

        source_id = ExternalTeamId.objects.filter(
            team_id=team.pk, provider="api_football",
        ).values_list("external_id", flat=True).first()
        if source_id:
            obj = (
                ProviderProductEntity.objects.filter(
                    provider_slug="api_football", entity_type="team",
                    external_id=str(source_id), source_endpoint="/teams",
                )
                .order_by("-observed_at", "-source_observation_id")
                .first()
            )
            # Never attach a native object claimed by ANOTHER canonical club.
            if obj and obj.canonical_id is not None and (
                obj.canonical_model != "football.team"
                or obj.canonical_id != team.pk
            ):
                obj = None

    if obj is None or not isinstance(obj.data, dict):
        return None

    native_team = obj.data.get("team")
    if (not isinstance(native_team, dict)
            or str(native_team.get("id") or "") != obj.external_id):
        return None

    venue = obj.data.get("venue")
    if not isinstance(venue, dict):
        return None

    name = venue.get("name")
    if not isinstance(name, str) or not name.strip():
        return None

    result = {
        "name": name.strip()[:160],
        "city": "",
        "capacity": None,
        "surface": "",
        "source": "API-Football",
    }
    if isinstance(venue.get("city"), str):
        result["city"] = venue["city"].strip()[:100]
    capacity = venue.get("capacity")
    if type(capacity) is int and 0 < capacity <= 300000:
        result["capacity"] = capacity
    if isinstance(venue.get("surface"), str):
        result["surface"] = venue["surface"].strip()[:80]
    return result


def enrich_official_api_squad(squad):
    """Attach height/weight only for EXACT API-Football player IDs.

    Call this only for the officially verified API-Football current team
    squad, never for PFL/BSD IDs (which live in separate ID namespaces).
    """
    ids = {
        str(p["id"]) for p in squad
        if isinstance(p, dict) and p.get("id") not in (None, "", 0)
    }
    if not ids:
        return squad

    profiles = {}
    for obs in (
        ProviderProductEntity.objects.filter(
            provider_slug="api_football", entity_type="player",
            source_endpoint="/players/profiles",
            external_id__in=ids,
        )
        .order_by("-observed_at", "-source_observation_id")
        .iterator(chunk_size=100)
    ):
        if obs.external_id in profiles or not isinstance(obs.data, dict):
            continue
        profile = obs.data.get("player")
        if (not isinstance(profile, dict)
                or str(profile.get("id") or "") != obs.external_id):
            continue
        profiles[obs.external_id] = profile

    result = []
    for player in squad:
        enriched = dict(player)
        profile = profiles.get(str(player.get("id")))
        if profile:
            for field in ("height", "weight"):
                value = profile.get(field)
                if isinstance(value, str) and 0 < len(value.strip()) <= 32:
                    enriched[field] = value.strip()
        result.append(enriched)
    return result


def fill_match_venue_referee(match, center):
    """Fill missing match facts, never override fresh Match Center data."""
    if center.get("venue") and center.get("referee"):
        return center
    obj = _latest_verified(
        model="football.match", pk=match.pk, kind="match",
        provider="api_football", endpoint="/fixtures",
    )
    if obj is None or not isinstance(obj.data, dict):
        return center

    fixture = obj.data.get("fixture")
    if (not isinstance(fixture, dict)
            or str(fixture.get("id") or "") != obj.external_id):
        return center

    if not center.get("venue"):
        venue = fixture.get("venue")
        value = venue.get("name") if isinstance(venue, dict) else None
        if isinstance(value, str) and value.strip():
            center["venue"] = value.strip()[:160]
    if not center.get("referee"):
        value = fixture.get("referee")
        if isinstance(value, str) and value.strip():
            center["referee"] = value.strip()[:160]
    return center


def match_period_scores(match):
    """Published half-time/extra-time scores only for verified canonical fixture."""
    obj = _latest_verified(
        model="football.match", pk=match.pk, kind="match",
        provider="api_football", endpoint="/fixtures",
    )
    if obj is None or not isinstance(obj.data, dict):
        return {}
    fixture = obj.data.get("fixture")
    if (not isinstance(fixture, dict)
            or str(fixture.get("id") or "") != obj.external_id):
        return {}
    score = obj.data.get("score")
    if not isinstance(score, dict):
        return {}

    result = {}
    for period in ("halftime", "extratime", "penalty"):
        values = score.get(period)
        if not isinstance(values, dict):
            continue
        home, away = values.get("home"), values.get("away")
        if (type(home) is int and type(away) is int
                and 0 <= home <= 30 and 0 <= away <= 30):
            result[period] = {"home": home, "away": away}
    return result
