"""Authenticated-or-public-after-final PRO Analytics 2.0 API contract.

Only the existing, immutable production PREMATCH 1X2 vector may currently
be served. New goal markets stay unavailable until a real qualification
experiment approves the underlying joint distribution.
"""
from django.conf import settings
from django.db.models import F
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response

from football.models import Match
from predictions.services.pro_analytics_access import pro_analytics_access
from predictions.services.product_records import product_prediction_queryset


SECTIONS = (
    "outcome", "both_teams_to_score", "total_goals",
    "team_totals", "exact_score", "goals_by_half",
    "yellow_cards", "corners", "extended_analysis",
)


def _private(response):
    response["Cache-Control"] = "private, no-store"
    response["Vary"] = "Cookie, Authorization"
    return response


@api_view(["GET"])
def pro_analytics(request, match_id):
    if not settings.MAGICSCORE_PRO_ANALYTICS_V2_ENABLED:
        return _private(Response({"error": "not_found"}, status=404))

    match = Match.objects.filter(pk=match_id).first()
    if match is None:
        return _private(Response({"error": "not_found"}, status=404))

    now = timezone.now()
    access = pro_analytics_access(match, request.user, now=now)
    common = {
        "schema_version": 2,
        "match_id": match.pk,
        "access": access.as_dict(),
    }
    if not access.allowed:
        # Fail closed: do not query, serialize, render or cache PRO values.
        return _private(Response({
            **common, "sections_available": list(SECTIONS),
        }))

    snapshot = product_prediction_queryset().filter(
        match=match, kickoff=match.start_timestamp,
        generated_at__lt=match.start_timestamp,
        generated_at__lte=now,
        data_cutoff__lte=F("generated_at"),
        data_cutoff__lt=match.start_timestamp,
        artifact_fit_cutoff__lte=F("generated_at"),
    ).first()

    if snapshot is None:
        return _private(Response({
            **common, "status": "UNAVAILABLE",
            "reason": "NO_VALID_PREMATCH_SNAPSHOT",
            "markets": {},
        }))

    return _private(Response({
        **common,
        "status": "LIMITED",
        "phase": "PREMATCH",
        "generated_at": snapshot.generated_at.isoformat(),
        "data_cutoff": snapshot.data_cutoff.isoformat(),
        "kickoff": snapshot.kickoff.isoformat(),
        "model_version": snapshot.model_version,
        "markets": {
            "outcome": {
                "status": "READY_EXISTING_MODEL",
                "probabilities": {
                    "home": snapshot.p_home,
                    "draw": snapshot.p_draw,
                    "away": snapshot.p_away,
                },
            },
            **{
                family: {
                    "status": "UNAVAILABLE",
                    "reason": "MODEL_NOT_YET_QUALIFIED",
                }
                for family in SECTIONS if family != "outcome"
            },
        },
        "note": "Frozen pre-match assessment, not an in-play prediction.",
    }))
