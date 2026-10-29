import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("football", "0009_retire_sofascore_canonical_fields"),
        ("predictions", "0025_canonical_odds_ledger_v2"),
    ]

    operations = [
        migrations.CreateModel(
            name="ApiFootballPrematchCollectionState",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("predictions", "Predictions"), ("injuries", "Injuries"), ("odds", "Odds")], max_length=16)),
                ("snapshot_label", models.CharField(max_length=16)),
                ("fixture_id", models.CharField(max_length=128)),
                ("selected_kickoff", models.DateTimeField()),
                ("status", models.CharField(choices=[("due", "Due"), ("empty", "Empty"), ("error", "Error"), ("captured", "Captured"), ("unavailable", "Provider unavailable"), ("blocked", "Blocked")], db_index=True, default="due", max_length=16)),
                ("first_seen_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("last_attempt_at", models.DateTimeField(blank=True, null=True)),
                ("next_attempt_at", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("attempts", models.PositiveSmallIntegerField(default=0)),
                ("consecutive_empty", models.PositiveSmallIntegerField(default=0)),
                ("last_error", models.CharField(blank=True, default="", max_length=255)),
            ],
        ),
        migrations.RemoveConstraint(model_name="apifootballinjurysnapshot", name="unique_api_football_injury_match_snapshot"),
        migrations.RemoveConstraint(model_name="apifootballoddssnapshot", name="unique_api_football_odds_match_snapshot"),
        migrations.RemoveConstraint(model_name="apifootballpredictionsnapshot", name="unique_api_football_prediction_match_snapshot"),
        migrations.AlterField(model_name="apifootballinjurysnapshot", name="snapshot_label", field=models.CharField(choices=[("T48", "T-48h"), ("T24", "T-24h"), ("T6", "T-6h")], db_index=True, default="T24", max_length=16)),
        migrations.AlterField(model_name="apifootballoddssnapshot", name="snapshot_label", field=models.CharField(choices=[("T48", "T-48h"), ("T24", "T-24h"), ("T6", "T-6h")], db_index=True, default="T24", max_length=16)),
        migrations.AlterField(model_name="apifootballpredictionsnapshot", name="captured_at", field=models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
        migrations.AlterField(model_name="apifootballpredictionsnapshot", name="snapshot_label", field=models.CharField(choices=[("T48", "T-48h"), ("T24", "T-24h"), ("T6", "T-6h")], default="T24", max_length=16)),
        migrations.AddConstraint(model_name="apifootballinjurysnapshot", constraint=models.UniqueConstraint(fields=("match", "snapshot_label", "kickoff", "captured_at"), name="unique_api_football_injury_match_snapshot")),
        migrations.AddConstraint(model_name="apifootballoddssnapshot", constraint=models.UniqueConstraint(fields=("match", "snapshot_label", "kickoff", "captured_at"), name="unique_api_football_odds_match_snapshot")),
        migrations.AddConstraint(model_name="apifootballpredictionsnapshot", constraint=models.UniqueConstraint(fields=("match", "snapshot_label", "kickoff", "captured_at"), name="unique_api_football_prediction_match_snapshot")),
        migrations.AddField(model_name="apifootballprematchcollectionstate", name="match", field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="football.match")),
        migrations.AddIndex(model_name="apifootballprematchcollectionstate", index=models.Index(fields=["kind", "status", "next_attempt_at"], name="api_football_prematch_due_idx")),
        migrations.AddConstraint(model_name="apifootballprematchcollectionstate", constraint=models.UniqueConstraint(fields=("match", "kind", "snapshot_label", "selected_kickoff"), name="uniq_api_football_prematch_state_slot")),
    ]
