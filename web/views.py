import json
import os
from urllib.parse import unquote
from urllib.parse import urlencode
from collections import OrderedDict
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db.models import Prefetch
from django.http import Http404, HttpResponsePermanentRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.utils.translation import get_language, gettext_lazy as _

from api.models import UserFavoriteTeam
from football.models import (
    ExternalTeamId,
    ExternalTournamentId,
    Match,
    Tournament,
)
from predictions.services.match_analysis import (
    build_match_analysis_payload,
)
from predictions.services.match_analysis_narrative import (
    render_match_analysis_narrative,
)
from predictions.services.product_records import (
    canonical_official_pick,
    product_official_pick_queryset,
    product_prediction_queryset,
)
from predictions.services.product_entitlements import (
    ProductEntitlementService,
)
from predictions.services.pro_analytics_access import access_state, can_view

from web.services.pro_goal_preview import goal_preview
from web.services.pro_set_piece_preview import set_piece_preview
from web.services.sponsor_slots import get_sponsor_ads
from web.services.home_index_cache import fixture_day_index_rows
from web.services.competition_catalog import navigation_groups
from web.services.media import (
    country_flag_url,
    team_logo_url,
    tournament_logo_url,
)

from web.services.tournaments import (
    DEFAULT_FAVORITE_API_FOOTBALL_IDS,
    LEAGUE_PRIORITIES,
    league_priority,
    tournament_presentation,
)


API_FOOTBALL = "api_football"

# Avoid >2 MiB uncompressed HTML; production previously had 1,630 cards.
HOME_MATCHES_PER_PAGE = 120  # LIVE only; the home view no longer paginates.
HOME_FAVORITE_CARD_LIMIT = 240
TOURNAMENT_DAY_CARD_LIMIT = 180
FAVORITE_LEAGUES_COOKIE = "magicscore.favorite_leagues.v1"
MAX_FAVORITE_LEAGUES = 48


def _selected_favorite_tournament_ids(request, defaults):
    """Browser favorites are canonical IDs, never user claims about access."""
    raw = request.COOKIES.get(FAVORITE_LEAGUES_COOKIE)
    if raw is None:
        return list(defaults)
    if len(raw) > 1200:
        return list(defaults)
    try:
        ids = json.loads(unquote(raw))
    except (TypeError, ValueError):
        return list(defaults)
    if not isinstance(ids, list):
        return list(defaults)
    result = []
    for item in ids[:MAX_FAVORITE_LEAGUES]:
        if not isinstance(item, (str, int)) or isinstance(item, bool):
            continue
        value = str(item)
        if value.isascii() and value.isdecimal() and 0 < int(value) < 2**63:
            tid = int(value)
            if tid not in result:
                result.append(tid)
    return result


def _bounded_groups(groups, limit):
    """Preserve visible favorites while bounding Match ORM/HTML work."""
    remaining = limit
    total = sum(len(group["matches"]) for group in groups)
    result = []
    for group in groups:
        take = min(remaining, len(group["matches"]))
        if take or not group["matches"]:
            result.append({**group, "matches": group["matches"][:take]})
        remaining -= take
    return result, total - min(total, limit)



def _paginate_match_groups(groups, requested_page):
    """Keep each fixture on exactly one crawlable page, in display order."""
    try:
        page = int(requested_page)
    except (ValueError, TypeError):
        raise Http404("Invalid match page")
    if page < 1:
        raise Http404("Invalid match page")

    total = sum(len(group["matches"]) for group in groups)
    pages = max(1, (total + HOME_MATCHES_PER_PAGE - 1) // HOME_MATCHES_PER_PAGE)
    if page > pages:
        raise Http404("Match page out of range")

    start = (page - 1) * HOME_MATCHES_PER_PAGE
    end = min(page * HOME_MATCHES_PER_PAGE, total)
    visible_groups = []
    offset = 0
    for group in groups:
        size = len(group["matches"])
        local_start = max(0, start - offset)
        local_end = min(size, end - offset)
        if local_start < local_end:
            visible_groups.append({
                **group, "matches": group["matches"][local_start:local_end],
            })
        offset += size
        if offset >= end:
            break
    return visible_groups, page, pages, total



OUTCOME_LABELS = {
    "H": _("П1"),
    "D": "X",
    "A": _("П2"),
}

OUTCOME_DESCRIPTIONS = {
    "H": _("Победа хозяев"),
    "D": _("Ничья"),
    "A": _("Победа гостей"),
}


LIVE_STATUSES = {
    "1H",
    "HT",
    "2H",
    "ET",
    "BT",
    "P",
    "LIVE",
    "IN PROGRESS",
}


FINISHED_STATUSES = {
    "FT",
    "AET",
    "PEN",
    "FINISHED",
}


POSTPONED_STATUSES = {
    "PST",
    "POSTPONED",
}

CANCELLED_STATUSES = {
    "CANC",
    "CANCELLED",
    "ABD",
    "ABANDONED",
    "AWD",
    "WO",
}

SUSPENDED_STATUSES = {
    "SUSP",
    "INT",
}


def _api_football_elapsed(match):
    raw = match.raw_data or {}
    api = raw.get("api_football") or {}

    fixture = api.get("fixture") or {}
    status = fixture.get("status") or {}

    if not status:
        status = api.get("status") or {}

    elapsed = status.get("elapsed")

    try:
        return int(elapsed) if elapsed is not None else None
    except (TypeError, ValueError):
        return None


def _match_status_label(match):
    status = (match.status or "").strip().upper()

    if status == "HT":
        return _("ПЕРЕРЫВ")

    if status in LIVE_STATUSES:
        elapsed = _api_football_elapsed(match)

        if elapsed is not None:
            return f"{elapsed}′"

        return "LIVE"

    if status in POSTPONED_STATUSES:
        return _("ПЕРЕНЕСЁН")

    if status in CANCELLED_STATUSES:
        return _("ОТМЕНЁН")

    if status in SUSPENDED_STATUSES:
        return _("ПРИОСТАНОВЛЕН")

    if status in FINISHED_STATUSES:
        return _("ЗАВЕРШЁН")

    return None


def _official_pick_preview_enabled(request):
    """
    Explicit local-only visual preview.

    Requires BOTH:
      MAGICSCORE_OFFICIAL_PICK_PREVIEW=1
      ?preview_official_pick=1

    Does not create database records.
    """
    return (
        os.getenv(
            "MAGICSCORE_OFFICIAL_PICK_PREVIEW"
        ) == "1"
        and request.GET.get(
            "preview_official_pick"
        ) == "1"
    )


def _make_official_pick_preview(snapshot):
    probability = float(
        snapshot.confidence or 0.78
    )

    return SimpleNamespace(
        id=-1,
        selected_outcome=(
            snapshot.predicted_outcome
        ),
        model_probability=probability,
        bookmaker_odds=1.52,
        market_fair_probability=max(
            0.0,
            probability - 0.08,
        ),
        edge=0.08,
        bookmaker_count=8,
        prediction_snapshot=snapshot,
        selected_at=timezone.now(),
    )


def _day_bounds(day, tz=None):
    tz = tz or timezone.get_current_timezone()
    start = timezone.make_aware(
        datetime.combine(day, time.min),
        tz,
    )

    end = timezone.make_aware(
        datetime.combine(
            day + timedelta(days=1),
            time.min,
        ),
        tz,
    )

    return start, end


def _requested_timezone(request):
    value = (
        request.GET.get("timezone")
        or request.COOKIES.get("magicscore_timezone")
    )

    if not value:
        tz = timezone.get_current_timezone()
        return tz, str(tz)

    try:
        return ZoneInfo(value), value
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        tz = timezone.get_current_timezone()
        return tz, str(tz)


def _requested_date(request, tz=None):
    value = request.GET.get("date")

    if not value:
        return timezone.localdate(timezone=tz)

    try:
        return date.fromisoformat(value)
    except ValueError:
        return timezone.localdate(timezone=tz)


def _match_state(match):
    status = (match.status or "").strip().upper()

    if status in LIVE_STATUSES:
        return "live"

    if status in POSTPONED_STATUSES:
        return "postponed"

    if status in CANCELLED_STATUSES:
        return "cancelled"

    if status in SUSPENDED_STATUSES:
        return "suspended"

    if (
        status in FINISHED_STATUSES
        or (
            match.home_score is not None
            and match.away_score is not None
            and match.start_timestamp < timezone.now()
        )
    ):
        return "finished"

    return "upcoming"


def _attach_media(matches, tournaments):
    team_ids = set()

    for match in matches:
        tournament_raw_id = (
            (match.tournament.raw_data or {})
            .get("api_football", {})
            .get("id")
        )
        team_ids.add(match.home_team_id)
        team_ids.add(match.away_team_id)

    tournament_ids = set(tournaments)

    team_provider_ids = dict(
        ExternalTeamId.objects
        .filter(
            provider=API_FOOTBALL,
            team_id__in=team_ids,
        )
        .values_list(
            "team_id",
            "external_id",
        )
    )

    tournament_provider_ids = dict(
        ExternalTournamentId.objects
        .filter(
            provider=API_FOOTBALL,
            tournament_id__in=tournament_ids,
        )
        .values_list(
            "tournament_id",
            "external_id",
        )
    )

    for match in matches:
        match.home_logo_url = team_logo_url(
            team_provider_ids.get(match.home_team_id)
            or (match.home_team.raw_data or {}).get("api_football", {}).get("id"),
            team_id=match.home_team_id,
            raw_logo_url=(
                (match.home_team.raw_data or {})
                .get("api_football", {})
                .get("logo")
            ),
            country_code=match.home_team.country_code,
            is_national=(match.home_team.raw_data or {}).get("api_football", {}).get("national") is True,
            pfl_raw_data=match.home_team.raw_data,
        )

        match.away_logo_url = team_logo_url(
            team_provider_ids.get(match.away_team_id)
            or (match.away_team.raw_data or {}).get("api_football", {}).get("id"),
            team_id=match.away_team_id,
            raw_logo_url=(
                (match.away_team.raw_data or {})
                .get("api_football", {})
                .get("logo")
            ),
            country_code=match.away_team.country_code,
            is_national=(match.away_team.raw_data or {}).get("api_football", {}).get("national") is True,
            pfl_raw_data=match.away_team.raw_data,
        )

        match.tournament_logo_url = tournament_logo_url(
            tournament_provider_ids.get(match.tournament_id)
            or tournament_raw_id
        )

        match.tournament_flag_url = country_flag_url(
            match.tournament.country_code
        )

    for tournament_id, tournament in tournaments.items():
        api_football_id = tournament_provider_ids.get(
            tournament_id
        ) or (tournament.raw_data or {}).get("api_football", {}).get("id")

        tournament.web_logo_url = tournament_logo_url(
            api_football_id
        )

        presentation = tournament_presentation(
            tournament,
            api_football_id=api_football_id,
        )

        tournament.web_api_football_id = (
            presentation.api_football_id
        )
        tournament.web_region_name = (
            presentation.region_name
        )
        tournament.web_display_name = (
            presentation.tournament_name
        )
        tournament.web_display_title = (
            presentation.title
        )
        tournament.web_is_favorite = (
            presentation.is_favorite
        )

        tournament.web_flag_url = (
            presentation.flag_url
            or country_flag_url(
                tournament.country_code
            )
        )


@never_cache
def home(request):
    # Legacy filtered/paginated homepage links become clean, crawlable routes.
    tournament = request.GET.get("tournament")
    if tournament is not None:
        if (len(tournament) > 18 or not tournament.isascii()
                or not tournament.isdecimal() or int(tournament) < 1):
            raise Http404("Invalid tournament")
        path = reverse("web:tournament-detail", args=[int(tournament)])
        params = [(key, request.GET[key]) for key in ("date", "timezone") if request.GET.get(key)]
        return HttpResponsePermanentRedirect(path + (("?" + urlencode(params)) if params else ""))
    if "page" in request.GET:
        params = [(key, request.GET[key]) for key in ("date", "timezone") if request.GET.get(key)]
        return HttpResponsePermanentRedirect(
            reverse("web:home") + (("?" + urlencode(params)) if params else "")
        )
    return _home_matches(request, live_only=False)


@never_cache
def tournament_detail(request, tournament_id):
    tournament = get_object_or_404(Tournament, pk=tournament_id)
    return _home_matches(request, live_only=False, tournament_obj=tournament)


@never_cache
def live_matches(request):
    """Dedicated current LIVE feed; read canonical matches only, no provider HTTP."""
    return _home_matches(request, live_only=True)


def _home_matches(request, *, live_only, tournament_obj=None):
    requested_timezone, timezone_name = _requested_timezone(request)
    selected_date = _requested_date(request, requested_timezone)
    start, end = _day_bounds(selected_date, requested_timezone)

    selected_tournament = str(tournament_obj.pk) if tournament_obj else ""

    default_favorite_by_provider = dict(
        ExternalTournamentId.objects
        .filter(
            provider=API_FOOTBALL,
            external_id__in=(
                DEFAULT_FAVORITE_API_FOOTBALL_IDS
            ),
        )
        .values_list(
            "external_id",
            "tournament_id",
        )
    )
    default_favorite_league_ids = [
        default_favorite_by_provider[provider_id]
        for provider_id in DEFAULT_FAVORITE_API_FOOTBALL_IDS
        if provider_id in default_favorite_by_provider
    ]

    selected_favorite_league_ids = _selected_favorite_tournament_ids(
        request, default_favorite_league_ids,
    )
    prediction_qs = product_prediction_queryset()

    if live_only:
        # Include matches crossing the viewer's midnight. Limit the window
        # to avoid showing indefinitely stale LIVE statuses if a provider
        # feed briefly stops updating. Same status definition as match cards.
        now = timezone.now()
        status_values = {
            variant
            for status in LIVE_STATUSES
            for variant in (status, status.lower(), status.title())
        }
        matches_query = Match.objects.filter(
            status__in=status_values,
            start_timestamp__gte=now - timedelta(hours=36),
            start_timestamp__lte=now + timedelta(minutes=15),
        )
    else:
        matches_query = Match.objects.filter(
            start_timestamp__gte=start,
            start_timestamp__lt=end,
        )

    # A small day index is enough for the competition sidebar, full-day
    # counters, favorites and display-order pagination. Do NOT hydrate
    # full Match/Team/Season JSON or prefetch predictions for every fixture.
    index_rows = fixture_day_index_rows(
        matches_query, start=start, end=end, live_only=live_only,
    )
    all_matches = [
        SimpleNamespace(
            pk=row[0], id=row[0],
            tournament_id=row[1],
            home_team_id=row[2], away_team_id=row[3],
            start_timestamp=row[4], status=row[5],
            home_score=row[6], away_score=row[7],
        )
        for row in index_rows
    ]

    tournament_match_counts = {}
    for match in all_matches:
        tournament_match_counts[match.tournament_id] = (
            tournament_match_counts.get(match.tournament_id, 0) + 1
        )

    # Only hydrate tournament identities needed for this surface. The country
    # directory uses a separately cached column-only query.
    if live_only:
        required_ids = set(tournament_match_counts)
    elif tournament_obj is not None:
        required_ids = {tournament_obj.pk}
    else:
        required_ids = set(selected_favorite_league_ids)
    tournament_by_id = Tournament.objects.in_bulk(required_ids)
    if tournament_obj is not None:
        tournament_by_id[tournament_obj.pk] = tournament_obj
    tournaments = OrderedDict(
        (tid, tournament_by_id[tid])
        for tid in sorted(tournament_by_id)
    )
    _attach_media([], tournaments)
    for tid, tournament in tournaments.items():
        tournament.web_match_count = tournament_match_counts.get(tid, 0)

    selected_tournament_obj = tournament_obj
    if live_only:
        matches = all_matches
    elif tournament_obj is not None:
        matches = [match for match in all_matches
                   if match.tournament_id == tournament_obj.pk]
    else:
        matches = [match for match in all_matches
                   if match.tournament_id in tournament_by_id]

    # A permanent tournament page is useful even on a fixture-free day.
    next_matches = []
    if tournament_obj is not None and not matches:
        next_matches = list(
            Match.objects
            .filter(tournament_id=tournament_obj.pk, start_timestamp__gte=end)
            .order_by("start_timestamp", "pk")
            .values("pk", "start_timestamp", "home_team__name", "away_team__name")[:5]
        )

    favorite_team_ids = set()
    if request.user.is_authenticated:
        favorite_team_ids = set(
            UserFavoriteTeam.objects
            .filter(user=request.user)
            .values_list("team_id", flat=True)
        )

    effective_plan = ProductEntitlementService.for_user(request.user).plan

    # These calculations depend only on the small index fields.
    for match in matches:
        match.web_pro_locked = not can_view(
            match, request.user, effective_plan=effective_plan,
        )
        match.web_state = _match_state(match)
        match.web_home_is_favorite = match.home_team_id in favorite_team_ids
        match.web_away_is_favorite = match.away_team_id in favorite_team_ids
        match.web_has_favorite = (
            match.web_home_is_favorite or match.web_away_is_favorite
        )

    grouped = OrderedDict()

    # Favorite competitions remain visible even on dates with zero fixtures.
    for tid, tournament in tournaments.items():
        priority = league_priority(tournament.name, tournament.country_code)
        grouped[tid] = {
            "tournament": tournament,
            "logo_url": tournament.web_logo_url,
            "flag_url": tournament.web_flag_url,
            "region_name": tournament.web_region_name,
            "display_name": tournament.web_display_name,
            "display_title": tournament.web_display_title,
            "is_favorite": tournament.web_is_favorite,
            "priority": priority,
            "is_priority": priority < len(LEAGUE_PRIORITIES),
            "has_user_favorite": False,
            "api_football_id": tournament.web_api_football_id,
            "matches": [],
            "live_count": 0,
        }

    for match in matches:
        key = match.tournament_id
        grouped[key]["matches"].append(match)
        grouped[key]["has_user_favorite"] = (
            grouped[key]["has_user_favorite"]
            or match.web_has_favorite
        )

        if match.web_state == "live":
            grouped[key]["live_count"] += 1

    for group in grouped.values():
        group["matches"].sort(
            key=lambda match: (
                not match.web_has_favorite,
                match.start_timestamp,
                match.pk,
            )
        )

    match_groups = sorted(
        grouped.values(),
        key=lambda group: (
            0 if group["is_priority"] else 1,
            group["priority"],
            group["region_name"].casefold(),
            group["display_name"].casefold(),
            group["tournament"].pk,
        ),
    )

    # Keep the full-day prediction counter without loading prediction
    # objects. Only currently-valid, viewable snapshots can count.
    readable_ids = [
        match.pk for match in matches if not match.web_pro_locked
    ]
    prediction_ids = (
        set(
            prediction_qs
            .filter(match_id__in=readable_ids)
            .order_by()
            .values_list("match_id", flat=True)
            .distinct()
        )
        if readable_ids else set()
    )
    # Home counters describe the full selected day, not only favorite cards.
    counter_matches = all_matches if not live_only and tournament_obj is None else matches
    counts = {
        "all": len(counter_matches),
        "live": sum(_match_state(match) == "live" for match in counter_matches),
        "upcoming": sum(_match_state(match) == "upcoming" for match in counter_matches),
        "finished": sum(_match_state(match) == "finished" for match in counter_matches),
        "predictions": sum(match.pk in prediction_ids for match in matches),
    }

    today = timezone.localdate(timezone=requested_timezone)

    language = (
        get_language()
        or "ru"
    ).split("-", 1)[0].lower()

    weekday_labels = {
        "ru": (
            "Пн",
            "Вт",
            "Ср",
            "Чт",
            "Пт",
            "Сб",
            "Вс",
        ),
        "uk": (
            "Пн",
            "Вт",
            "Ср",
            "Чт",
            "Пт",
            "Сб",
            "Нд",
        ),
        "en": (
            "Mon",
            "Tue",
            "Wed",
            "Thu",
            "Fri",
            "Sat",
            "Sun",
        ),
    }

    weekdays = weekday_labels.get(
        language,
        weekday_labels["en"],
    )

    navigation_dates = []

    for offset in range(-10, 11):
        navigation_date = today + timedelta(days=offset)
        label = weekdays[
            navigation_date.weekday()
        ]

        navigation_dates.append(
            {
                "date": navigation_date,
                "label": label,
                "is_selected": (
                    navigation_date
                    == selected_date
                ),
                "is_today": (
                    navigation_date
                    == today
                ),
                "today_label": (
                    _("Сегодня")
                    if navigation_date == today
                    else ""
                ),
            }
        )

    if live_only:
        match_groups, page_number, total_pages, total_matches = _paginate_match_groups(
            match_groups, request.GET.get("page", "1")
        )
        omitted_match_count = 0
    else:
        cap = TOURNAMENT_DAY_CARD_LIMIT if tournament_obj else HOME_FAVORITE_CARD_LIMIT
        match_groups, omitted_match_count = _bounded_groups(match_groups, cap)
        page_number = total_pages = 1
        total_matches = len(matches)

    # Full ORM objects, team JSON and prediction snapshots are fetched for
    # the current page ONLY, never for the complete day's fixture index.
    page_ids = [
        fixture.pk
        for group in match_groups
        for fixture in group["matches"]
    ]
    readable_page_ids = [
        fixture.pk
        for group in match_groups
        for fixture in group["matches"]
        if not fixture.web_pro_locked
    ]
    page_objects = {
        match.pk: match
        for match in (
            Match.objects
            .filter(pk__in=page_ids)
            .select_related("home_team", "away_team", "tournament", "season")
            .prefetch_related(
                Prefetch(
                    "magicscore_prediction_snapshots",
                    queryset=prediction_qs.filter(
                        match_id__in=readable_page_ids
                    ),
                    to_attr="_web_predictions",
                ),
            )
        )
    } if page_ids else {}

    matches = []
    for group in match_groups:
        hydrated_matches = []
        for fixture in group["matches"]:
            match = page_objects[fixture.pk]
            match.web_pro_locked = fixture.web_pro_locked
            match.web_state = fixture.web_state
            match.web_home_is_favorite = fixture.web_home_is_favorite
            match.web_away_is_favorite = fixture.web_away_is_favorite
            match.web_has_favorite = fixture.web_has_favorite
            predictions = (
                getattr(match, "_web_predictions", [])
                if not match.web_pro_locked else []
            )
            match.web_prediction = predictions[0] if predictions else None
            match.web_prediction_label = (
                OUTCOME_LABELS.get(
                    match.web_prediction.predicted_outcome,
                    match.web_prediction.predicted_outcome,
                )
                if match.web_prediction is not None else None
            )
            match.web_status_label = _match_status_label(match)
            match.web_live_minute = (
                _api_football_elapsed(match)
                if (match.status or "").strip().lower() == "live"
                else None
            )
            hydrated_matches.append(match)
            matches.append(match)
        group["matches"] = hydrated_matches

    _attach_media(matches, tournaments)
    top_matches = sorted(
        (match for match in matches if match.web_prediction is not None),
        key=lambda match: (
            float(match.web_prediction.confidence or 0),
            -match.id,
        ),
        reverse=True,
    )[:6]

    def page_url(number):
        # Stable query order makes each page's self-canonical URL deterministic.
        params = []
        if not live_only:
            params.append(("date", selected_date.isoformat()))
        if request.GET.get("timezone"):
            params.append(("timezone", timezone_name))
        if selected_tournament_obj is not None:
            params.append(("tournament", str(selected_tournament_obj.pk)))
        params.append(("page", str(number)))
        return f"{request.path}?{urlencode(params)}"

    home_pagination = {
        "number": page_number,
        "total_pages": total_pages,
        "total_matches": total_matches,
        "current_url": page_url(page_number),
        "previous_url": page_url(page_number - 1) if page_number > 1 else "",
        "next_url": page_url(page_number + 1) if page_number < total_pages else "",
    }

    with timezone.override(requested_timezone):
        return render(
            request,
            "web/home.html",
            {
                "home_pagination": home_pagination,
                "omitted_match_count": omitted_match_count,
                "next_matches": next_matches,
                "catalog_groups": navigation_groups(),
                "selected_favorite_league_ids": selected_favorite_league_ids,
                "is_tournament_page": tournament_obj is not None,
                "matches": matches,
                "match_groups": match_groups,
                "top_matches": top_matches,
                "default_favorite_league_ids": (
                    default_favorite_league_ids
                ),
                "tournaments": list(
                    tournaments.values()
                ),
                "home_sponsor_ads": get_sponsor_ads("home"),
                "selected_tournament": (
                    selected_tournament
                ),
                "selected_tournament_obj": (
                    selected_tournament_obj
                ),
                "selected_date": selected_date,
                "today": today,
                "selected_timezone": timezone_name,
                "previous_date": (
                    selected_date
                    - timedelta(days=1)
                ),
                "next_date": (
                    selected_date
                    + timedelta(days=1)
                ),
                "is_today": (
                    selected_date == today
                ),
                "navigation_dates": navigation_dates,
                "favorite_team_ids": favorite_team_ids,
                "counts": counts,
                "live_only": live_only,
            },
        )


@never_cache
def match_detail(request, match_id):
    from web.services.team_center import team_url
    from web.services.match_center import build_match_center
    from web.services.tournaments import tournament_presentation

    match = get_object_or_404(
        Match.objects.select_related(
            "home_team",
            "away_team",
            "tournament",
            "season",
        ),
        pk=match_id,
    )

    team_provider_ids = dict(
        ExternalTeamId.objects
        .filter(
            provider=API_FOOTBALL,
            team_id__in=[
                match.home_team_id,
                match.away_team_id,
            ],
        )
        .values_list(
            "team_id",
            "external_id",
        )
    )

    tournament_provider_id = (
        ExternalTournamentId.objects
        .filter(
            provider=API_FOOTBALL,
            tournament_id=(
                match.tournament_id
            ),
        )
        .values_list(
            "external_id",
            flat=True,
        )
        .first()
    ) or (match.tournament.raw_data or {}).get("api_football", {}).get("id")

    match.home_logo_url = team_logo_url(
        team_provider_ids.get(match.home_team_id)
        or (match.home_team.raw_data or {}).get("api_football", {}).get("id"),
        team_id=match.home_team_id,
        raw_logo_url=(
            (match.home_team.raw_data or {})
            .get("api_football", {})
            .get("logo")
        ),
        country_code=match.home_team.country_code,
        is_national=(match.home_team.raw_data or {}).get("api_football", {}).get("national") is True,
        pfl_raw_data=match.home_team.raw_data,
    )

    match.away_logo_url = team_logo_url(
        team_provider_ids.get(match.away_team_id)
        or (match.away_team.raw_data or {}).get("api_football", {}).get("id"),
        team_id=match.away_team_id,
        raw_logo_url=(
            (match.away_team.raw_data or {})
            .get("api_football", {})
            .get("logo")
        ),
        country_code=match.away_team.country_code,
        is_national=(match.away_team.raw_data or {}).get("api_football", {}).get("national") is True,
        pfl_raw_data=match.away_team.raw_data,
    )

    match.home_team_url = team_url(
        match.home_team
    )

    match.away_team_url = team_url(
        match.away_team
    )

    match.tournament_logo_url = (
        tournament_logo_url(
            tournament_provider_id
        )
    )

    match.tournament_flag_url = (
        country_flag_url(
            match.tournament.country_code
        )
    )

    tournament_ui = tournament_presentation(
        match.tournament,
        tournament_provider_id,
    )

    match.tournament_display_title = (
        tournament_ui.title
    )

    match.tournament_display_flag_url = (
        tournament_ui.flag_url
        or match.tournament_flag_url
    )

    pro_access_state = access_state(match, request.user)
    pro_visible = pro_access_state != "LOCKED"

    prediction = (
        product_prediction_queryset()
        .filter(match=match)
        .first()
        if pro_visible else None
    )

    # Research-only probabilities from SAVED pre-match SOS lambda values.
    # This is NOT the frozen 0.75 SOS v3 ensemble; no re-fitting or HTTP.
    experimental_goals = goal_preview(prediction, match) if pro_visible else None
    experimental_counts = (
        set_piece_preview(match)
        if pro_visible and _match_state(match) != "cancelled" else None
    )

    official_pick = (
        canonical_official_pick(list(
            product_official_pick_queryset().filter(match=match)
        ))
        if pro_visible else None
    )

    if (
        official_pick is None
        and prediction is not None
        and _official_pick_preview_enabled(request)
    ):
        official_pick = (
            _make_official_pick_preview(
                prediction
            )
        )

    official_pick_label = None

    if official_pick is not None:
        official_pick_label = (
            OUTCOME_LABELS.get(
                official_pick.selected_outcome,
                official_pick.selected_outcome,
            )
        )

    prediction_label = None

    if prediction is not None:
        prediction_label = (
            OUTCOME_LABELS.get(
                prediction.predicted_outcome,
                prediction.predicted_outcome,
            )
        )

    analysis_language = get_language() or "ru"

    analysis_as_of = min(
        timezone.now(),
        match.start_timestamp - timedelta(seconds=1),
    )

    analysis_narrative = None
    if pro_visible:
        analysis_payload = build_match_analysis_payload(
            match,
            analysis_as_of=analysis_as_of,
            language=analysis_language,
        )
        analysis_narrative = render_match_analysis_narrative(
            analysis_payload,
            language=analysis_language,
        )

    match_center = build_match_center(
        match
    )

    favorite_team_ids = set()
    if request.user.is_authenticated:
        favorite_team_ids = set(
            UserFavoriteTeam.objects
            .filter(user=request.user)
            .values_list("team_id", flat=True)
        )

    entitlement = (
        ProductEntitlementService
        .for_user(request.user)
        .as_dict()
    )

    return render(
        request,
        "web/match_detail.html",
        {
            "match": match,
            "prediction": prediction,
            "experimental_goals": experimental_goals,
            "experimental_counts": experimental_counts,
            "official_pick": official_pick,
            "official_pick_label": official_pick_label,
            "prediction_label": (
                prediction_label
            ),
            "prediction_description": (
                OUTCOME_DESCRIPTIONS.get(
                    prediction.predicted_outcome
                )
                if prediction is not None
                else None
            ),
            "analysis_narrative": (
                analysis_narrative
            ),
            "pro_access_state": pro_access_state,
            "match_state": (
                _match_state(match)
            ),
            "match_center": (
                match_center
            ),
            "match_sponsor_ad": next(iter(get_sponsor_ads("match")), None),
            "home_is_favorite": (
                match.home_team_id
                in favorite_team_ids
            ),
            "away_is_favorite": (
                match.away_team_id
                in favorite_team_ids
            ),
            "entitlement": entitlement,
            "back_date": timezone.localtime(
                match.start_timestamp
            ).date(),
        },
    )


def match_live_state(request, match_id):
    """
    Browser polling endpoint.

    Important:
    reads only local Match/RawMatchData.
    It never calls API-Football.
    """
    from django.http import JsonResponse

    from web.services.match_center import (
        build_match_live_state,
    )

    match = get_object_or_404(
        Match,
        pk=match_id,
    )

    return JsonResponse(
        build_match_live_state(
            match
        )
    )
