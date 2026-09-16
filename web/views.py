from django.shortcuts import get_object_or_404, render

from football.models import Match
from predictions.models import MagicscorePredictionSnapshot


MODEL_VERSION = "magicscore_1x2_v0.9.1"
SNAPSHOT_LABEL = "PROSPECTIVE"


OUTCOME_LABELS = {
    "H": "1",
    "D": "X",
    "A": "2",
}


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
        prediction_label = OUTCOME_LABELS.get(
            prediction.predicted_outcome,
            prediction.predicted_outcome,
        )

    context = {
        "match": match,
        "prediction": prediction,
        "prediction_label": prediction_label,
    }

    return render(
        request,
        "web/match_detail.html",
        context,
    )
