from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("web", "0003_unique_email_ci")]

    operations = [
        migrations.CreateModel(
            name="ControlTelemetrySnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("source", models.CharField(choices=[("local_collector", "Local collector")], max_length=32)),
                ("observed_at", models.DateTimeField()),
                ("received_at", models.DateTimeField(auto_now_add=True)),
                ("event_id", models.UUIDField(unique=True)),
                ("schema_version", models.PositiveSmallIntegerField(default=1)),
                ("payload", models.JSONField()),
            ],
            options={
                "ordering": ("-observed_at", "-received_at"),
                "indexes": [models.Index(fields=["source", "-observed_at"], name="control_source_observed_idx")],
                "constraints": [
                    models.CheckConstraint(condition=models.Q(("source", "local_collector")), name="control_source_allowed"),
                    models.CheckConstraint(condition=models.Q(("schema_version", 1)), name="control_schema_v1"),
                ],
            },
        ),
    ]
