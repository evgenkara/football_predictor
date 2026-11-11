from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db.models import Prefetch, Q
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.utils.translation import get_language
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import api_view
from rest_framework.decorators import authentication_classes
from rest_framework.decorators import permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from api.models import UserFavoriteTeam
from web.templatetags.entity_names import (
    curated_team_search_aliases,
    identity_team_search_records,
    team_name_i18n,
)
from football.models import (
    ExternalMatchId,
    ExternalTeamId,
    ExternalTournamentId,
    Match,
    RawMatchData,
    Team,
    Tournament,
)
from provider_data.product_models import ProviderProductEntity
from predictions.services.product_entitlements import (
    ProductEntitlementService,
)
from predictions.services.pro_analytics_access import access_state, can_view
from predictions.services.match_analysis import (
    build_match_analysis_payload,
)
from predictions.services.match_analysis_narrative import (
    render_match_analysis_narrative,
)
from predictions.services.product_records import (
    OFFICIAL_PICK_VERSIONS,
    canonical_official_pick,
    product_official_pick_queryset,
    product_prediction_queryset,
)
from web.services.match_center import build_match_center
from web.services.team_center import build_team_center
from web.services.tournaments import league_priority

from .i18n import localized_api_view
from .authentication import MobileBearerAuthentication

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
    serialize_team,
)


API_FOOTBALL = "api_football"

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
    return _day_bounds_in_timezone(selected_date, tz)


def _day_bounds_in_timezone(selected_date, tz):
    start = timezone.make_aware(
        datetime.combine(selected_date, time.min),
        tz,
    )
    end = timezone.make_aware(
        datetime.combine(selected_date + timedelta(days=1), time.min),
        tz,
    )
    return start, end


def _parse_home_day(request):
    raw_timezone = request.query_params.get("timezone")
    if "timezone" not in request.query_params:
        requested_timezone = timezone.get_current_timezone()
    else:
        try:
            requested_timezone = ZoneInfo(raw_timezone)
        except (TypeError, ValueError, ZoneInfoNotFoundError):
            return None, None, Response(
                {
                    "error": {
                        "code": "invalid_timezone",
                        "message": "timezone must be a valid IANA timezone",
                    }
                },
                status=400,
            )

    raw_date = request.query_params.get("date")
    if not raw_date:
        selected_date = timezone.now().astimezone(
            requested_timezone
        ).date()
    else:
        try:
            selected_date = date.fromisoformat(raw_date)
            if selected_date.isoformat() != raw_date:
                raise ValueError
        except (TypeError, ValueError):
            return None, None, Response(
                {
                    "error": {
                        "code": "invalid_date",
                        "message": "date must use YYYY-MM-DD format",
                    }
                },
                status=400,
            )

    return selected_date, requested_timezone, None


def _prediction_queryset():
    return product_prediction_queryset()


def _pick_queryset():
    return product_official_pick_queryset()


def _canonical_official_pick(picks):
    return canonical_official_pick(picks)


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
            Prefetch(
                "raw_data_items",
                queryset=RawMatchData.objects.filter(
                    provider=API_FOOTBALL,
                    data_type=RawMatchData.DataType.FIXTURE,
                ).order_by("-fetched_at", "-pk"),
                to_attr="_api_fixture_status_rows",
            ),
        )
    )


def _attach_product_records(matches, *, user):
    # One entitlement read per response, not one account DB query per match.
    plan = ProductEntitlementService.for_user(user).plan
    for match in matches:
        if can_view(match, effective_plan=plan):
            predictions = getattr(match, "_product_predictions", ())
            picks = getattr(match, "_product_official_picks", ())
        else:
            predictions, picks = (), ()
        match.product_prediction = predictions[0] if predictions else None
        match.product_official_pick = _canonical_official_pick(picks)


MATCH_ANALYSIS_SAFETY_MARGIN = timedelta(seconds=1)


def _generated_at():
    return timezone.now().isoformat()


def _match_analysis_as_of(match):
    latest_safe = (
        match.start_timestamp
        - MATCH_ANALYSIS_SAFETY_MARGIN
    )

    return min(
        timezone.now(),
        latest_safe,
    )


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
@authentication_classes([MobileBearerAuthentication, SessionAuthentication])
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
@authentication_classes([MobileBearerAuthentication, SessionAuthentication])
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
@authentication_classes([MobileBearerAuthentication, SessionAuthentication])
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
@authentication_classes([MobileBearerAuthentication, SessionAuthentication])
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


@never_cache
@api_view(["GET"])
@localized_api_view
def home(request):
    selected_date, requested_timezone, error = _parse_home_day(request)
    if error is not None:
        return error

    start, end = _day_bounds_in_timezone(
        selected_date,
        requested_timezone,
    )
    matches = list(
        product_match_queryset()
        .filter(start_timestamp__gte=start, start_timestamp__lt=end)
        .order_by("start_timestamp", "pk")
    )
    _attach_product_records(matches, user=request.user)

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


@never_cache
@api_view(["GET"])
@localized_api_view
def search(request):
    """Bounded public lookup over canonical entities and saved player cards."""
    query = " ".join(str(request.query_params.get("q") or "").split())[:64]
    if len(query) < 2:
        return Response({"schema_version": 1, "query": query, "results": []})

    aliases = curated_team_search_aliases(query)
    identity_query = Q(pk__in=())
    for team_id, canonical_name, country, gender in identity_team_search_records(query):
        identity_query |= (
            Q(pk=team_id)
            & Q(name__iexact=canonical_name)
            & Q(country_code__iexact=country)
            & Q(gender__iexact=gender)
        )
    teams = list(Team.objects.filter(
        identity_query
        | Q(name__istartswith=query)
        | Q(short_name__istartswith=query)
        | Q(name__in=aliases)
        | Q(short_name__in=aliases)
    ).distinct().order_by("name", "pk")[:12])
    tournaments = list(Tournament.objects.filter(
        name__istartswith=query
    ).order_by("name", "pk")[:8])
    team_ids = {
        row.team_id: row for row in ExternalTeamId.objects.filter(
            provider=API_FOOTBALL, team_id__in=[team.pk for team in teams],
        )
    }
    tournament_ids = {
        row.tournament_id: row for row in ExternalTournamentId.objects.filter(
            provider=API_FOOTBALL,
            tournament_id__in=[tournament.pk for tournament in tournaments],
        )
    }
    for team in teams:
        team._api_football_ids = [team_ids[team.pk]] if team.pk in team_ids else []
    for tournament in tournaments:
        tournament._api_football_ids = (
            [tournament_ids[tournament.pk]] if tournament.pk in tournament_ids else []
        )

    results = [
        {"type": "team", **serialize_team(team)} for team in teams
    ] + [
        {"type": "competition", **serialize_league(tournament)}
        for tournament in tournaments
    ]

    # Dedicated indexed columns avoid a JSON full scan. LIMIT alone would not.
    normalized_query = " ".join(query.casefold().split())
    player_rows = (ProviderProductEntity.objects.filter(
        provider_slug=API_FOOTBALL,
        entity_type="player",
    ).filter(
        Q(search_name__startswith=normalized_query)
        | Q(search_first_name__startswith=normalized_query)
        | Q(search_last_name__startswith=normalized_query)
    ).order_by("external_id", "-observed_at")[:40])
    seen_players = set()
    for row in player_rows:
        if row.external_id in seen_players or not str(row.external_id).isdigit():
            continue
        data = row.data if isinstance(row.data, dict) else {}
        player = data.get("player") if isinstance(data.get("player"), dict) else data
        if str(player.get("id") or "") != str(row.external_id):
            continue
        name = str(player.get("name") or "").strip()
        if not name:
            continue
        seen_players.add(row.external_id)
        results.append({
            "type": "player",
            "id": int(row.external_id),
            "name": name[:160],
            "display_name": name[:160],
            "photo": player.get("photo") or None,
            "subtitle": str(player.get("nationality") or "")[:80],
        })
        if len(seen_players) >= 12:
            break

    return Response({
        "schema_version": 1,
        "query": query,
        "results": results[:30],
    })


@api_view(["GET"])
@localized_api_view
def team_detail(request, team_id):
    team = Team.objects.filter(pk=team_id).first()
    if team is None:
        return Response(
            {
                "error": {
                    "code": "not_found",
                    "message": "team not found",
                }
            },
            status=404,
        )

    team_center = build_team_center(team)
    recent_ids = [
        row["match"].pk for row in team_center["recent_matches"]
    ]
    upcoming_ids = [
        row["match"].pk for row in team_center["upcoming_matches"]
    ]
    ordered_ids = recent_ids + upcoming_ids

    matches = list(
        product_match_queryset().filter(pk__in=ordered_ids)
    )
    _attach_product_records(matches, user=request.user)
    matches_by_id = {match.pk: match for match in matches}
    recent_matches = [
        matches_by_id[match_id]
        for match_id in recent_ids
        if match_id in matches_by_id
    ]
    upcoming_matches = [
        matches_by_id[match_id]
        for match_id in upcoming_ids
        if match_id in matches_by_id
    ]

    reference_match = (
        upcoming_matches[0]
        if upcoming_matches
        else (recent_matches[0] if recent_matches else None)
    )
    league = (
        serialize_league(reference_match.tournament)
        if reference_match is not None
        else None
    )
    standings = None
    if reference_match is not None:
        match_center = build_match_center(reference_match)
        if match_center["standings"]["available"]:
            standings = match_center["standings"]

    from web.services.native_player_sections import team_native_activity
    native_activity = team_native_activity(
        team, team_center["squad"], team_center["squad_source"],
    )
    public_squad = []
    for player in team_center["squad"][:120]:
        if not isinstance(player, dict):
            continue
        name = str(player.get("name") or "").strip()
        if not name:
            continue
        api_player_id = None
        if team_center["squad_source"] == "api_football" and player.get("profile_url"):
            value = player.get("id")
            if str(value or "").isdigit() and int(value) > 0:
                api_player_id = int(value)
        public_squad.append({
            "api_player_id": api_player_id,
            "name": name[:160],
            "number": player.get("number") if type(player.get("number")) is int else None,
            "position": str(player.get("position") or "")[:40],
            "photo": player.get("photo") or None,
            "nationality": str(player.get("nationality") or "")[:80],
        })

    return Response(
        {
            "schema_version": 1,
            "generated_at": _generated_at(),
            **({"native_activity": native_activity}
               if any(native_activity.values()) else {}),
            "team": {
                "id": team.pk,
                "name": team.name,
                "display_name": team_name_i18n(team),
                "logo": team_center["team_logo"],
                "country": team.country_code or None,
                **({"stadium": team_center["stadium"]}
                   if team_center.get("stadium") else {}),
            },
            "league": league,
            "recent_matches": [
                serialize_match(match) for match in recent_matches
            ],
            "upcoming_matches": [
                serialize_match(match) for match in upcoming_matches
            ],
            "squad": public_squad,
            "standings": standings,
        }
    )


@api_view(["GET"])
@localized_api_view
def competition_detail(request, tournament_id):
    tournament = Tournament.objects.filter(pk=tournament_id).first()
    if tournament is None:
        return Response(
            {"error": {"code": "not_found", "message": "competition not found"}},
            status=404,
        )
    now = timezone.now()
    upcoming = list(product_match_queryset().filter(
        tournament=tournament, start_timestamp__gte=now,
    ).order_by("start_timestamp", "pk")[:20])
    results = list(product_match_queryset().filter(
        tournament=tournament, start_timestamp__lt=now,
        home_score__isnull=False, away_score__isnull=False,
    ).order_by("-start_timestamp", "-pk")[:20])
    _attach_product_records(upcoming + results, user=request.user)
    tournament._api_football_ids = list(ExternalTournamentId.objects.filter(
        provider=API_FOOTBALL, tournament=tournament,
    )[:1])
    return Response({
        "schema_version": 1,
        "generated_at": _generated_at(),
        "competition": serialize_league(tournament),
        "upcoming_matches": [serialize_match(match) for match in upcoming],
        "recent_matches": [serialize_match(match) for match in results],
    })


@api_view(["GET"])
@localized_api_view
def native_player_detail(request, player_id):
    """Exact API-Football player ID. Same data and empty-state as public web."""
    from web.services.native_player_sections import player_profile

    data = player_profile(player_id)
    if data is None:
        return Response(
            {"error": {"code": "not_found", "message": "player not found"}},
            status=404,
        )
    return Response({
        "schema_version": 1,
        "generated_at": _generated_at(),
        "source": "api_football",
        "player": data["player"],
        "statistics": data["statistics"],
        "career_by_season": data["career_by_season"],
        "career_table": data["career_table"],
        "transfers": data["transfers"],
        "injury_reports": data["injury_reports"],
        "sidelined_reports": data["sidelined_reports"],
        "trophies": data["trophies"],
        "observed_at": (
            data["observed_at"].isoformat()
            if data["observed_at"] is not None else None
        ),
    })


@never_cache
@api_view(["GET"])
@localized_api_view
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
    _attach_product_records(matches, user=request.user)

    return Response(
        {
            "date": selected_date.isoformat(),
            "count": count,
            "limit": limit,
            "results": [serialize_legacy_match(match) for match in matches],
        }
    )


@never_cache
@api_view(["GET"])
@localized_api_view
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

    _attach_product_records((match,), user=request.user)
    match_center = build_match_center(match)
    response = Response({
        "schema_version": 1,
        "generated_at": _generated_at(),
        "match": serialize_match(match),
        "prediction": serialize_prediction(match.product_prediction),
        "official_pick": serialize_official_pick(match.product_official_pick),
        "sections": serialize_sections(match_center),
        "access": {"state": access_state(match, request.user)},
    })
    response["Cache-Control"] = "private, no-store"
    return response


@never_cache
@api_view(["GET"])
@localized_api_view
def match_analysis(request, match_id):
    match = (
        product_match_queryset()
        .filter(pk=match_id)
        .first()
    )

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

    state = access_state(match, request.user)
    if state == "LOCKED":
        response = Response({
            "schema_version": 2,
            "access": {"state": "LOCKED", "required_plan": "PRO"},
            "sections_available": ["1x2", "goal_totals", "btts", "score", "analysis"],
        })
        response["Cache-Control"] = "private, no-store"
        return response

    analysis_as_of = _match_analysis_as_of(
        match
    )

    language = get_language() or "ru"

    payload = build_match_analysis_payload(
        match,
        analysis_as_of=analysis_as_of,
        language=language,
    )

    narrative = render_match_analysis_narrative(
        payload,
        language=language,
    )

    response = Response({
        "generated_at": _generated_at(),
        **payload,
        "narrative": narrative,
        "access": {"state": state},
    })
    response["Cache-Control"] = "private, no-store"
    return response


@never_cache
@api_view(["GET"])
@localized_api_view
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
    plan = ProductEntitlementService.for_user(request.user).plan
    rows = [pick for pick in rows if can_view(pick.match, effective_plan=plan)]

    response = Response({
        "schema_version": 1,
        "generated_at": _generated_at(),
        "date": selected_date.isoformat(),
        "count": len(rows),
        "picks": [serialize_pick(pick) for pick in rows],
    })
    response["Cache-Control"] = "private, no-store"
    return response
