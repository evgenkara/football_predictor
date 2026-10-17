from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("web", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="WikimediaPlayerEnrichment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("api_player_id", models.PositiveBigIntegerField(unique=True)),
                ("wikidata_qid", models.CharField(blank=True, max_length=24)),
                ("state", models.CharField(default="pending", max_length=20)),
                ("data", models.JSONField(blank=True, default=dict)),
                ("checked_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "indexes": [
                    models.Index(
                        fields=["state", "checked_at"],
                        name="wm_player_enrich_state_idx",
                    ),
                ],
            },
        ),
    ]
