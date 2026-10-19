"""Read-only comparison of independent probabilities for one match.

This endpoint does not qualify, publish, or select paid predictions.
MARKET_CONSENSUS is bookmaker-derived, never branded as a Magicscore model.
"""

from django.conf import settings
from django.db.models import F
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response

from football.models import Match
from predictions.models import ApiFootballOddsSnapshot
from predictions.services.prediction_engine_vnext.serving import predict_snapshot
from predictions.services.product_records import product_prediction_queryset
from predictions.services.pro_analytics_access import pro_analytics_access


def _model_payload(match, now):
    snapshot = (
        product_prediction_queryset()
        .filter(
            match_id=match.pk,
            kickoff=match.start_timestamp,
            generated_at__lte=now,
            data_cutoff__lte=F("generated_at"),
            artifact_fit_cutoff__lte=F("generated_at"),
        )
        .first()
    )
    if snapshot is None:
        return {
            "status": "UNAVAILABLE",
            "source": "MAGICSCORE_V091",
            "probabilities": None,
        }

    return {
        "status": "READY",
        "source": "MAGICSCORE_V091",
        "snapshot_id": snapshot.pk,
        "generated_at": snapshot.generated_at.isoformat(),
        "data_cutoff": snapshot.data_cutoff.isoformat(),
        "probabilities": {
            "home": snapshot.p_home,
            "draw": snapshot.p_draw,
            "away": snapshot.p_away,
        },
        "selected_outcome": snapshot.predicted_outcome,
    }


def _market_payload(match, now):
    empty = {
        "status": "UNAVAILABLE",
        "source": "MARKET_CONSENSUS",
        "markets": {},
    }
    if match.start_timestamp <= now:
        return {**empty, "reason": "AFTER_KICKOFF"}

    snapshot = (
        ApiFootballOddsSnapshot.objects
        .filter(
            match_id=match.pk,
            snapshot_label="T24",
            available=True,
            kickoff=match.start_timestamp,
            captured_at__lte=now,
            captured_at__lt=match.start_timestamp,
        )
        .order_by("-captured_at", "-pk")
        .first()
    )
    if snapshot is None:
        return {**empty, "reason": "NO_PREMATCH_ODDS"}

    # The VNext bridge independently checks raw fixture ID, canonical
    # provider identity, kickoff, source timestamps, and bookmaker quorum.
    response = predict_snapshot(snapshot, as_of=now)

    if response["status"] != "READY":
        return {
            **empty,
            "status": response["status"],
            "reason": response.get("reason"),
        }

    return {
        "status": "READY",
        "source": "MARKET_CONSENSUS",
        "snapshot_id": snapshot.pk,
        "captured_at": snapshot.captured_at.isoformat(),
        "markets": response["markets"],
    }


@api_view(["GET"])
def probability_profile(request, match_id):
    """Expose independent model and market data without product promotion."""
    match = Match.objects.filter(pk=match_id).first()
    if match is None:
        return Response(
            {"error": {"code": "not_found", "message": "match not found"}},
            status=404,
        )

    now = timezone.now()
    if settings.MAGICSCORE_PRO_ANALYTICS_V2_ENABLED:
        access = pro_analytics_access(match, request.user, now=now)
        if not access.allowed:
            response = Response({
                "error": {"code": "pro_required", "message": "PRO required"},
            }, status=403)
            response["Cache-Control"] = "private, no-store"
            response["Vary"] = "Cookie, Authorization"
            return response

    response = Response({
        "schema_version": 1,
        "match_id": match.pk,
        "kickoff": match.start_timestamp.isoformat(),
        "as_of": now.isoformat(),
        "v091": _model_payload(match, now),
        "market": _market_payload(match, now),
        "qualification_status": "NOT_EVALUATED",
    })
    if settings.MAGICSCORE_PRO_ANALYTICS_V2_ENABLED:
        response["Cache-Control"] = "private, no-store"
        response["Vary"] = "Cookie, Authorization"
    return response
