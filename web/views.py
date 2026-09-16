from collections import OrderedDict
from datetime import date, datetime, time, timedelta

from django.db.models import Prefetch
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from football.models import (
    ExternalTeamId,
    ExternalTournamentId,
    Match,
)
from predictions.models import MagicscorePredictionSnapshot

from web.services.media import (
    country_flag_url,
    team_logo_url,
    tournament_logo_url,
)


MODEL_VERSION = "magicscore_1x2_v0.9.1"
SNAPSHOT_LABEL = "PROSPECTIVE"
API_FOOTBALL = "api_football"


OUTCOME_LABELS = {
    "H": "П1",
    "D": "X",
    "A": "П2",
}

OUTCOME_DESCRIPTIONS = {
    "H": "Победа хозяев",
    "D": "Ничья",
    "A": "Победа гостей",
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


def _day_bounds(day):
    tz = timezone.get_current_timezone()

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


def _requested_date(request):
    value = request.GET.get("date")

    if not value:
        return timezone.localdate()

    try:
        return date.fromisoformat(value)
    except ValueError:
        return timezone.localdate()


def _match_state(match):
    status = (match.status or "").strip().upper()

    if status in LIVE_STATUSES:
        return "live"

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
            team_provider_ids.get(
                match.home_team_id
            )
        )

        match.away_logo_url = team_logo_url(
            team_provider_ids.get(
                match.away_team_id
            )
        )

        match.tournament_logo_url = tournament_logo_url(
            tournament_provider_ids.get(
                match.tournament_id
            )
        )

        match.tournament_flag_url = country_flag_url(
            match.tournament.country_code
        )

    for tournament_id, tournament in tournaments.items():
        tournament.web_logo_url = tournament_logo_url(
            tournament_provider_ids.get(
                tournament_id
            )
        )

        tournament.web_flag_url = country_flag_url(
            tournament.country_code
        )


def home(request):
    selected_date = _requested_date(request)
    start, end = _day_bounds(selected_date)

    selected_tournament = request.GET.get(
        "tournament",
        "",
    )

    prediction_qs = (
        MagicscorePredictionSnapshot.objects
        .filter(
            model_version=MODEL_VERSION,
            snapshot_label=SNAPSHOT_LABEL,
        )
        .order_by("-generated_at")
    )

    base_matches = (
        Match.objects
        .filter(
            start_timestamp__gte=start,
            start_timestamp__lt=end,
        )
        .select_related(
            "home_team",
            "away_team",
            "tournament",
            "season",
        )
        .prefetch_related(
            Prefetch(
                "magicscore_prediction_snapshots",
                queryset=prediction_qs,
                to_attr="_web_predictions",
            )
        )
        .order_by(
            "start_timestamp",
            "tournament__name",
        )
    )

    all_matches = list(base_matches)

    tournaments = OrderedDict()

    for match in all_matches:
        tournaments[match.tournament_id] = (
            match.tournament
        )

    _attach_media(
        all_matches,
        tournaments,
    )

    selected_tournament_obj = None

    if selected_tournament:
        try:
            tournament_id = int(
                selected_tournament
            )
        except ValueError:
            tournament_id = None

        if tournament_id:
            selected_tournament_obj = (
                tournaments.get(
                    tournament_id
                )
            )

            matches = [
                match
                for match in all_matches
                if match.tournament_id
                == tournament_id
            ]

        else:
            matches = all_matches

    else:
        matches = all_matches

    for match in matches:
        predictions = getattr(
            match,
            "_web_predictions",
            [],
        )

        match.web_prediction = (
            predictions[0]
            if predictions
            else None
        )

        match.web_prediction_label = (
            OUTCOME_LABELS.get(
                match.web_prediction.predicted_outcome,
                match.web_prediction.predicted_outcome,
            )
            if match.web_prediction is not None
            else None
        )

        match.web_state = _match_state(
            match
        )

    grouped = OrderedDict()

    for match in matches:
        key = match.tournament_id

        if key not in grouped:
            grouped[key] = {
                "tournament": match.tournament,
                "logo_url": (
                    match.tournament_logo_url
                ),
                "flag_url": (
                    match.tournament_flag_url
                ),
                "matches": [],
            }

        grouped[key]["matches"].append(
            match
        )

    prediction_matches = [
        match
        for match in matches
        if match.web_prediction is not None
    ]

    top_matches = sorted(
        prediction_matches,
        key=lambda match: (
            bool(
                match.web_prediction
                .high_confidence
            ),
            float(
                match.web_prediction
                .confidence
                or 0
            ),
        ),
        reverse=True,
    )[:6]

    counts = {
        "all": len(matches),
        "live": sum(
            match.web_state == "live"
            for match in matches
        ),
        "upcoming": sum(
            match.web_state == "upcoming"
            for match in matches
        ),
        "finished": sum(
            match.web_state == "finished"
            for match in matches
        ),
    }

    today = timezone.localdate()

    return render(
        request,
        "web/home.html",
        {
            "matches": matches,
            "match_groups": list(
                grouped.values()
            ),
            "top_matches": top_matches,
            "tournaments": list(
                tournaments.values()
            ),
            "selected_tournament": (
                selected_tournament
            ),
            "selected_tournament_obj": (
                selected_tournament_obj
            ),
            "selected_date": selected_date,
            "today": today,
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
            "counts": counts,
        },
    )


def match_detail(request, match_id):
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
    )

    match.home_logo_url = team_logo_url(
        team_provider_ids.get(
            match.home_team_id
        )
    )

    match.away_logo_url = team_logo_url(
        team_provider_ids.get(
            match.away_team_id
        )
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

    prediction = (
        MagicscorePredictionSnapshot.objects
        .filter(
            match=match,
            model_version=MODEL_VERSION,
            snapshot_label=SNAPSHOT_LABEL,
        )
        .order_by("-generated_at")
        .first()
    )

    prediction_label = None

    if prediction is not None:
        prediction_label = (
            OUTCOME_LABELS.get(
                prediction.predicted_outcome,
                prediction.predicted_outcome,
            )
        )

    return render(
        request,
        "web/match_detail.html",
        {
            "match": match,
            "prediction": prediction,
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
            "match_state": (
                _match_state(match)
            ),
        },
    )
