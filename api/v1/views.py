from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime, time, timedelta

from django.db.models import Prefetch
from django.utils import timezone
from rest_framework.authentication import (
    BasicAuthentication,
    SessionAuthentication,
)
from rest_framework.decorators import api_view
from rest_framework.decorators import authentication_classes
from rest_framework.decorators import permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from api.models import UserFavoriteTeam
from football.models import (
    ExternalMatchId,
    ExternalTeamId,
    ExternalTournamentId,
    Match,
    Team,
)
from predictions.models import MagicscorePredictionSnapshot, OfficialPick
from predictions.services.product_entitlements import (
    ProductEntitlementService,
)
from predictions.services.product_sync import MODEL_VERSION, SNAPSHOT_LABEL
from web.services.match_center import build_match_center

from .serializers import (
    serialize_league,
    serialize_favorite_team,
    serialize_legacy_match,
    serialize_match,
    serialize_match_summary,
    serialize_official_pick,
    serialize_pick,
    serialize_prediction,
    serialize_sections,
)


API_FOOTBALL = "api_football"

OFFICIAL_PICK_VERSIONS = (
    OfficialPick.SELECTION_VERSION_V2,
    OfficialPick.SELECTION_VERSION_V1,
)
OFFICIAL_PICK_VERSION_PRIORITY = {
    version: priority
    for priority, version in enumerate(reversed(OFFICIAL_PICK_VERSIONS), 1)
}

LEAGUE_PRIORITIES = (
    ("england", ("premier league",)),
    ("spain", ("laliga", "la liga")),
    ("italy", ("serie a",)),
    ("germany", ("bundesliga",)),
    ("france", ("ligue 1",)),
    (
        "ukraine",
        ("premier league", "ukrainian premier league", "premier liha"),
    ),
)


def league_priority(name, country):
    """Return a deterministic product rank without database IDs."""

    normalized_name = " ".join(
        str(name or "").casefold().replace("-", " ").split()
    )
    normalized_country = " ".join(
        str(country or "").casefold().replace("-", " ").split()
    )
    country_aliases = {
        "gb": "england",
        "gb eng": "england",
        "eng": "england",
        "uk": "england",
        "es": "spain",
        "esp": "spain",
        "it": "italy",
        "ita": "italy",
        "de": "germany",
        "deu": "germany",
        "fr": "france",
        "fra": "france",
        "ua": "ukraine",
        "ukr": "ukraine",
    }
    normalized_country = country_aliases.get(
        normalized_country,
        normalized_country,
    )

    for priority, (expected_country, names) in enumerate(LEAGUE_PRIORITIES):
        if (
            normalized_country == expected_country
            and normalized_name in names
        ):
            return priority

    return len(LEAGUE_PRIORITIES)


def _parse_date(request):
    raw_date = request.query_params.get("date")
    if not raw_date:
        return timezone.localdate(), None

    try:
        selected_date = date.fromisoformat(raw_date)
        if selected_date.isoformat() != raw_date:
            raise ValueError
        return selected_date, None
    except (TypeError, ValueError):
        return None, Response(
            {
                "error": {
                    "code": "invalid_date",
                    "message": "date must use YYYY-MM-DD format",
                }
            },
            status=400,
        )


def _day_bounds(selected_date):
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(
        datetime.combine(selected_date, time.min),
        tz,
    )
    return start, start + timedelta(days=1)


def _prediction_queryset():
    return (
        MagicscorePredictionSnapshot.objects
        .filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=SNAPSHOT_LABEL,
        )
        .order_by("-generated_at", "-pk")
    )


def _pick_queryset():
    return (
        OfficialPick.objects
        .filter(selection_version__in=OFFICIAL_PICK_VERSIONS)
        .select_related("prediction_snapshot", "odds_snapshot")
        .order_by("-selected_at", "-pk")
    )


def _canonical_official_pick(picks):
    """Choose the current product version, with stable fallback ordering."""

    return max(
        picks,
        key=lambda pick: (
            OFFICIAL_PICK_VERSION_PRIORITY[pick.selection_version],
            pick.selected_at,
            pick.pk,
        ),
        default=None,
    )


def _canonical_official_picks(picks):
    grouped = OrderedDict()
    for pick in picks:
        grouped.setdefault(pick.match_id, []).append(pick)

    return [
        _canonical_official_pick(match_picks)
        for match_picks in grouped.values()
    ]


def product_match_queryset():
    return (
        Match.objects
        .select_related("home_team", "away_team", "tournament", "season")
        .prefetch_related(
            Prefetch(
                "external_ids",
                queryset=ExternalMatchId.objects.filter(
                    provider=API_FOOTBALL
                ),
                to_attr="_api_football_ids",
            ),
            Prefetch(
                "home_team__external_ids",
                queryset=ExternalTeamId.objects.filter(
                    provider=API_FOOTBALL
                ),
                to_attr="_api_football_ids",
            ),
            Prefetch(
                "away_team__external_ids",
                queryset=ExternalTeamId.objects.filter(
                    provider=API_FOOTBALL
                ),
                to_attr="_api_football_ids",
            ),
            Prefetch(
                "tournament__external_ids",
                queryset=ExternalTournamentId.objects.filter(
                    provider=API_FOOTBALL
                ),
                to_attr="_api_football_ids",
            ),
            Prefetch(
                "magicscore_prediction_snapshots",
                queryset=_prediction_queryset(),
                to_attr="_product_predictions",
            ),
            Prefetch(
                "official_magicscore_picks",
                queryset=_pick_queryset(),
                to_attr="_product_official_picks",
            ),
        )
    )


def _attach_product_records(matches):
    for match in matches:
        predictions = getattr(match, "_product_predictions", ())
        picks = getattr(match, "_product_official_picks", ())
        match.product_prediction = predictions[0] if predictions else None
        match.product_official_pick = _canonical_official_pick(picks)


def _generated_at():
    return timezone.now().isoformat()


def _entitlement_for(request):
    return ProductEntitlementService.for_user(request.user).as_dict()


def _favorite_team_queryset():
    return UserFavoriteTeam.objects.select_related("team").prefetch_related(
        Prefetch(
            "team__external_ids",
            queryset=ExternalTeamId.objects.filter(provider=API_FOOTBALL),
            to_attr="_api_football_ids",
        )
    )


@api_view(["GET"])
@authentication_classes([BasicAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def me(request):
    user = request.user
    return Response(
        {
            "schema_version": 1,
            "user": {
                "id": user.pk,
                "username": user.get_username() or None,
                "email": user.email or None,
            },
            "entitlement": _entitlement_for(request),
        }
    )


@api_view(["GET"])
@authentication_classes([BasicAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def subscription(request):
    entitlement = _entitlement_for(request)
    return Response(
        {
            "schema_version": 1,
            "plan": entitlement["plan"],
            "status": entitlement["subscription_status"],
            "is_trial": entitlement["is_trial"],
            "trial_ends_at": entitlement["trial_ends_at"],
            "renews_at": entitlement["renews_at"],
            "features": entitlement["features"],
            "is_admin": entitlement["is_admin"],
        }
    )


@api_view(["GET", "POST"])
@authentication_classes([BasicAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def favorites(request):
    if request.method == "GET":
        rows = _favorite_team_queryset().filter(user=request.user)
        return Response(
            {
                "schema_version": 1,
                "teams": [serialize_favorite_team(row) for row in rows],
            }
        )

    if not isinstance(request.data, dict) or request.data.get("type") != "team":
        return Response(
            {
                "error": {
                    "code": "invalid_favorite",
                    "message": "type must be team",
                }
            },
            status=400,
        )

    team_id = request.data.get("id")
    if isinstance(team_id, bool):
        team_id = None
    try:
        team_id = int(team_id)
    except (TypeError, ValueError):
        team_id = None

    team = Team.objects.filter(pk=team_id).first() if team_id else None
    if team is None:
        return Response(
            {
                "error": {
                    "code": "team_not_found",
                    "message": "team not found",
                }
            },
            status=404,
        )

    favorite, created = UserFavoriteTeam.objects.get_or_create(
        user=request.user,
        team=team,
    )
    favorite = _favorite_team_queryset().get(pk=favorite.pk)
    return Response(
        {
            "schema_version": 1,
            "favorite": serialize_favorite_team(favorite),
        },
        status=201 if created else 200,
    )


@api_view(["DELETE"])
@authentication_classes([BasicAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def favorite_detail(request, favorite_id):
    favorite = UserFavoriteTeam.objects.filter(
        pk=favorite_id,
        user=request.user,
    ).first()
    if favorite is None:
        return Response(
            {
                "error": {
                    "code": "favorite_not_found",
                    "message": "favorite not found",
                }
            },
            status=404,
        )

    favorite.delete()
    return Response(status=204)


@api_view(["GET"])
def home(request):
    selected_date, error = _parse_date(request)
    if error is not None:
        return error

    start, end = _day_bounds(selected_date)
    matches = list(
        product_match_queryset()
        .filter(start_timestamp__gte=start, start_timestamp__lt=end)
        .order_by("start_timestamp", "pk")
    )
    _attach_product_records(matches)

    leagues = OrderedDict()
    for match in matches:
        tournament = match.tournament
        priority = league_priority(tournament.name, tournament.country_code)
        group = leagues.setdefault(
            tournament.pk,
            {
                **serialize_league(tournament, priority=priority),
                "matches": [],
            },
        )
        group["matches"].append(serialize_match_summary(match))

    ordered_leagues = sorted(
        leagues.values(),
        key=lambda league: (
            league["priority"],
            league["country"].casefold(),
            league["name"].casefold(),
            league["id"],
        ),
    )

    return Response(
        {
            "schema_version": 1,
            "generated_at": _generated_at(),
            "date": selected_date.isoformat(),
            "leagues": ordered_leagues,
        }
    )


@api_view(["GET"])
def match_list(request):
    """Compatibility list endpoint retained from the existing API."""

    selected_date, error = _parse_date(request)
    if error is not None:
        return error

    start, end = _day_bounds(selected_date)
    queryset = product_match_queryset().filter(
        start_timestamp__gte=start,
        start_timestamp__lt=end,
    )

    status_filter = request.query_params.get("status")
    if status_filter:
        queryset = queryset.filter(status=status_filter)

    try:
        limit = int(request.query_params.get("limit", "200"))
    except ValueError:
        return Response({"error": "limit must be an integer."}, status=400)

    if limit < 1 or limit > 500:
        return Response(
            {"error": "limit must be between 1 and 500."},
            status=400,
        )

    queryset = queryset.order_by("start_timestamp", "pk")
    count = queryset.count()
    matches = list(queryset[:limit])
    _attach_product_records(matches)

    return Response(
        {
            "date": selected_date.isoformat(),
            "count": count,
            "limit": limit,
            "results": [serialize_legacy_match(match) for match in matches],
        }
    )


@api_view(["GET"])
def match_detail(request, match_id):
    match = product_match_queryset().filter(pk=match_id).first()
    if match is None:
        return Response(
            {
                "error": {
                    "code": "not_found",
                    "message": "match not found",
                }
            },
            status=404,
        )

    _attach_product_records((match,))
    match_center = build_match_center(match)
    return Response(
        {
            "schema_version": 1,
            "generated_at": _generated_at(),
            "match": serialize_match(match),
            "prediction": serialize_prediction(match.product_prediction),
            "official_pick": serialize_official_pick(
                match.product_official_pick
            ),
            "sections": serialize_sections(match_center),
        }
    )


@api_view(["GET"])
def picks(request):
    selected_date, error = _parse_date(request)
    if error is not None:
        return error

    start, end = _day_bounds(selected_date)
    queryset = (
        _pick_queryset()
        .filter(
            match__start_timestamp__gte=start,
            match__start_timestamp__lt=end,
        )
        .select_related(
            "match__home_team",
            "match__away_team",
            "match__tournament",
        )
        .prefetch_related(
            Prefetch(
                "match__external_ids",
                queryset=ExternalMatchId.objects.filter(
                    provider=API_FOOTBALL
                ),
                to_attr="_api_football_ids",
            ),
            Prefetch(
                "match__home_team__external_ids",
                queryset=ExternalTeamId.objects.filter(
                    provider=API_FOOTBALL
                ),
                to_attr="_api_football_ids",
            ),
            Prefetch(
                "match__away_team__external_ids",
                queryset=ExternalTeamId.objects.filter(
                    provider=API_FOOTBALL
                ),
                to_attr="_api_football_ids",
            ),
        )
        .order_by("match__start_timestamp", "match_id", "pk")
    )
    rows = _canonical_official_picks(list(queryset))

    return Response(
        {
            "schema_version": 1,
            "generated_at": _generated_at(),
            "date": selected_date.isoformat(),
            "count": len(rows),
            "picks": [serialize_pick(pick) for pick in rows],
        }
    )
