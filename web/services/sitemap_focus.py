"""Build search discovery cohorts OFFLINE from already stored product data."""
from __future__ import annotations

from datetime import timedelta

from django.db import connection, transaction
from django.db.models import F, Q
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.utils import timezone

from football.models import Match
from provider_data.product_models import ProviderProductEntity


def _text_path(*keys):
    value = "data"
    for key in keys[:-1]:
        value = KeyTransform(key, value)
    return KeyTextTransform(keys[-1], value)


def detailed_player_ids():
    """Conservative SQL shortlist: exact native card, biography and season data.

    Require genuine team and league names in the first saved /players season
    observation, matching fields rendered by player_profile. This is a
    discovery heuristic, not an exhaustive rendered-profile quality audit.
    No per-player page rendering, provider HTTP or JSON payload hydration.
    """
    nonblank = r"[^[:space:]]"
    return {
        int(pk)
        for pk in ProviderProductEntity.objects.filter(
            provider_slug="api_football", entity_type="player",
            source_endpoint="/players", external_id__regex=r"^[1-9][0-9]*$",
        ).alias(
            focus_id=_text_path("player", "id"),
            focus_name=_text_path("player", "name"),
            focus_nationality=_text_path("player", "nationality"),
            focus_birth=_text_path("player", "birth", "date"),
            focus_team=_text_path("statistics", "0", "team", "name"),
            focus_league=_text_path("statistics", "0", "league", "name"),
        ).filter(
            focus_id=F("external_id"),
            focus_name__regex=nonblank,
            focus_team__regex=nonblank,
            focus_league__regex=nonblank,
        ).filter(
            Q(focus_nationality__regex=nonblank)
            | Q(focus_birth__regex=r"^[12][0-9]{3}-[0-9]{2}-[0-9]{2}$")
        ).order_by().values_list("external_id", flat=True).distinct()
    }


def build_focus_cohorts(public_player_ids, now=None):
    now = now or timezone.now()
    eligible = Match.objects.exclude(status__iexact="CANC").exclude(
        status__iexact="CANCELLED",
    ).exclude(status__iexact="ABD").exclude(status__iexact="ABANDONED")
    # Start-time index; newest current fixtures discoverable independently
    # of the very large chronological archive.
    matches = eligible.filter(
        start_timestamp__gte=now - timedelta(days=7),
        start_timestamp__lt=now + timedelta(days=14),
    ).order_by().values_list("pk", flat=True)
    tournaments = eligible.filter(
        start_timestamp__gte=now - timedelta(days=120),
        start_timestamp__lt=now + timedelta(days=120),
    ).order_by().values_list("tournament_id", flat=True).distinct()
    # Isolate the optional discovery queries from normal request traffic.
    # Roll back only this read transaction if the offline budget is exceeded.
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '120s'")
        result = {
            "tournaments": sorted(tournaments),
            "matches": sorted(matches),
            "players": sorted(set(public_player_ids) & detailed_player_ids()),
        }
    return result
