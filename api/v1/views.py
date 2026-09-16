from datetime import date, datetime, time, timedelta

from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from django.utils import timezone

from rest_framework.decorators import api_view
from rest_framework.response import Response

from football.models import Match
from predictions.models import MagicscorePredictionSnapshot

from .serializers import (
    MODEL_VERSION,
    SNAPSHOT_LABEL,
    MatchSerializer,
)


def match_queryset():
    prediction_qs = (
        MagicscorePredictionSnapshot.objects
        .filter(
            model_version=MODEL_VERSION,
            snapshot_label=SNAPSHOT_LABEL,
        )
        .order_by("-generated_at")
    )

    return (
        Match.objects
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
                to_attr="_api_predictions",
            )
        )
    )


@api_view(["GET"])
def match_list(request):
    raw_date = request.query_params.get("date")

    if raw_date:
        try:
            selected_date = date.fromisoformat(raw_date)
        except ValueError:
            return Response(
                {
                    "error": (
                        "Invalid date. "
                        "Expected YYYY-MM-DD."
                    )
                },
                status=400,
            )
    else:
        selected_date = timezone.localdate()

    tz = timezone.get_current_timezone()

    start = timezone.make_aware(
        datetime.combine(
            selected_date,
            time.min,
        ),
        tz,
    )

    end = start + timedelta(days=1)

    queryset = (
        match_queryset()
        .filter(
            start_timestamp__gte=start,
            start_timestamp__lt=end,
        )
    )

    status_filter = request.query_params.get("status")

    if status_filter:
        queryset = queryset.filter(
            status=status_filter
        )

    raw_limit = request.query_params.get(
        "limit",
        "200",
    )

    try:
        limit = int(raw_limit)
    except ValueError:
        return Response(
            {"error": "limit must be an integer."},
            status=400,
        )

    if limit < 1 or limit > 500:
        return Response(
            {
                "error": (
                    "limit must be between 1 and 500."
                )
            },
            status=400,
        )

    queryset = queryset.order_by(
        "start_timestamp",
        "id",
    )

    count = queryset.count()
    matches = list(queryset[:limit])

    serializer = MatchSerializer(
        matches,
        many=True,
    )

    return Response(
        {
            "date": selected_date.isoformat(),
            "count": count,
            "limit": limit,
            "results": serializer.data,
        }
    )


@api_view(["GET"])
def match_detail(request, match_id):
    match = get_object_or_404(
        match_queryset(),
        pk=match_id,
    )

    serializer = MatchSerializer(match)

    return Response(serializer.data)
