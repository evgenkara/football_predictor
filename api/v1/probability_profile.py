"""Read-only comparison of independent probabilities for one match.

This endpoint does not qualify, publish, or select paid predictions.
MARKET_CONSENSUS is bookmaker-derived, never branded as a Magicscore model.
"""

from django.db.models import F
from django.utils import timezone
from django.views.decorators.cache import never_cache
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import api_view, authentication_classes
from .authentication import MobileBearerAuthentication
from rest_framework.response import Response

from football.models import Match
from predictions.models import ApiFootballOddsSnapshot
from predictions.services.prediction_engine_vnext.serving import predict_snapshot
from predictions.services.public_market_consensus import public_market_consensus
from predictions.services.product_records import product_prediction_queryset
from predictions.services.pro_analytics_access import access_state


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

    # Preferred product path: normalized, verified bookmaker observations
    # transported by Product Sync. Never mistake v0.9.1 model for a market.
    consensus = public_market_consensus(match, as_of=now)
    if consensus:
        return {
            "status": "READY",
            "source": "MARKET_CONSENSUS",
            "snapshot_id": None,
            "markets": consensus,
        }

    # Legacy T24 fallback for installations that still carry full trusted
    # raw receipts. Old export-only metadata (without raw) cannot qualify.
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

    # Legacy VNext yields H/D/A; the public API contract is HOME/DRAW/AWAY.
    # Use an explicit lossless alias map; never derive odds from the model.
    markets = dict(response["markets"])
    if "1X2" in markets:
        row = dict(markets["1X2"])
        probabilities = row.get("probabilities") or {}
        if set(probabilities) == {"H", "D", "A"}:
            row["probabilities"] = {
                "HOME": probabilities["H"],
                "DRAW": probabilities["D"],
                "AWAY": probabilities["A"],
            }
            markets["1X2"] = row

    return {
        "status": "READY",
        "source": "MARKET_CONSENSUS",
        "snapshot_id": snapshot.pk,
        "captured_at": snapshot.captured_at.isoformat(),
        "markets": markets,
    }


@never_cache
@api_view(["GET"])
@authentication_classes([MobileBearerAuthentication, SessionAuthentication])
def probability_profile(request, match_id):
    """Expose independent model and market data without product promotion."""
    match = Match.objects.filter(pk=match_id).first()
    if match is None:
        return Response(
            {"error": {"code": "not_found", "message": "match not found"}},
            status=404,
        )

    now = timezone.now()
    state = access_state(match, request.user, now=now)
    if state == "LOCKED":
        response = Response({
            "schema_version": 2,
            "match_id": match.pk,
            "access": {"state": "LOCKED", "required_plan": "REGISTERED"},
        })
        response["Cache-Control"] = "private, no-store"
        return response
    response = Response({
        "schema_version": 1,
        "match_id": match.pk,
        "kickoff": match.start_timestamp.isoformat(),
        "as_of": now.isoformat(),
        "v091": _model_payload(match, now),
        "market": _market_payload(match, now),
        "qualification_status": "NOT_EVALUATED",
        "access": {"state": state},
    })
    response["Cache-Control"] = "private, no-store"
    return response
