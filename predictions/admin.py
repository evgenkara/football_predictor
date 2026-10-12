from django.contrib import admin

from predictions.models import MagicscorePredictionSnapshot


@admin.register(MagicscorePredictionSnapshot)
class MagicscorePredictionSnapshotAdmin(admin.ModelAdmin):
    list_display = (
        "match",
        "model_version",
        "kickoff",
        "generated_at",
        "predicted_outcome",
        "confidence",
        "high_confidence",
        "settlement_status",
        "correct",
    )
    list_filter = ("model_version", "high_confidence", "settlement_status")
    raw_id_fields = ("match",)

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ()
        return tuple(
            "match" if field_name == "match_id" else field_name
            for field_name in MagicscorePredictionSnapshot.PREDICTION_FIELDS
        )
