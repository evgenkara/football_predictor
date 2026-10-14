"""Website provider-native JSON entity projection."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("provider_data", "0008_provider_archive_daily_usage"),
    ]

    operations = [
        migrations.CreateModel(
            name="ProviderProductEntity",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True, serialize=False,
                    verbose_name="ID",
                )),
                ("identity_hash", models.CharField(max_length=64, unique=True)),
                ("provider_slug", models.CharField(max_length=64, db_index=True)),
                ("entity_type", models.CharField(max_length=40, db_index=True)),
                ("external_id", models.CharField(max_length=128, db_index=True)),
                ("source_endpoint", models.CharField(max_length=500)),
                ("source_pointer", models.CharField(max_length=255, blank=True)),
                ("source_observation_id", models.PositiveBigIntegerField()),
                ("source_receipt_id", models.PositiveBigIntegerField()),
                ("observed_at", models.DateTimeField(db_index=True)),
                ("raw_sha256", models.CharField(max_length=64)),
                ("data", models.JSONField()),
                ("canonical_model", models.CharField(max_length=80, blank=True)),
                ("canonical_id", models.PositiveBigIntegerField(
                    null=True, blank=True,
                )),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "indexes": [
                    models.Index(
                        fields=("provider_slug", "entity_type", "external_id"),
                        name="product_native_lookup_idx",
                    ),
                ],
            },
        ),
    ]
