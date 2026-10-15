"""UTC-day shared live request cap and upstream remaining tracking."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("provider_data", "0007_provider_full_fidelity_archive"),
    ]
    operations = [
        migrations.CreateModel(
            name="ProviderArchiveDayUsage",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True, serialize=False,
                    verbose_name="ID",
                )),
                ("day", models.DateField(db_index=True)),
                ("scope", models.CharField(max_length=40)),
                ("requests", models.PositiveIntegerField(default=0)),
                ("live_requests", models.PositiveIntegerField(default=0)),
                ("upstream_limit", models.PositiveIntegerField(
                    null=True, blank=True,
                )),
                ("upstream_remaining", models.PositiveIntegerField(
                    null=True, blank=True,
                )),
                ("source_observed_at", models.DateTimeField(
                    null=True, blank=True,
                )),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.AddConstraint(
            model_name="providerarchivedayusage",
            constraint=models.UniqueConstraint(
                fields=("day", "scope"), name="uniq_arch_day_scope",
            ),
        ),
    ]
