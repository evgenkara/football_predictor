"""Provider full-fidelity append-only HTTP observations + resumable queue."""
import django.db.models.deletion
from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [("provider_data", "0006_providermatchlineupobservation_and_more")]

    operations = [
        migrations.CreateModel(
            name="ProviderArchiveTask",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True,
                    serialize=False, verbose_name="ID",
                )),
                ("request_hash", models.CharField(max_length=64)),
                ("endpoint", models.CharField(max_length=500)),
                ("params", models.JSONField(default=dict)),
                ("source_since", models.DateField(blank=True, null=True)),
                ("resource_kind", models.CharField(blank=True, max_length=40)),
                ("resource_id", models.CharField(blank=True, max_length=128)),
                ("priority", models.IntegerField(default=100)),
                ("refresh_seconds", models.PositiveIntegerField(default=0)),
                ("status", models.CharField(db_index=True, default="pending", max_length=16)),
                ("attempts", models.PositiveIntegerField(default=0)),
                ("not_before", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ("last_observed_at", models.DateTimeField(blank=True, null=True)),
                ("last_http_status", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("last_error", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("provider", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="archive_tasks", to="provider_data.provider",
                )),
            ],
        ),
        migrations.CreateModel(
            name="ProviderArchiveReceipt",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True,
                    serialize=False, verbose_name="ID",
                )),
                ("observed_at", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ("endpoint", models.CharField(max_length=500)),
                ("params", models.JSONField(default=dict)),
                ("method", models.CharField(default="GET", max_length=8)),
                ("http_status", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("raw_body_gzip", models.BinaryField(default=bytes)),
                ("raw_body_size", models.PositiveBigIntegerField(default=0)),
                ("raw_sha256", models.CharField(max_length=64)),
                ("content_type", models.CharField(blank=True, max_length=120)),
                ("response_headers", models.JSONField(default=dict)),
                ("elapsed_ms", models.PositiveIntegerField(default=0)),
                ("transport_error", models.TextField(blank=True)),
                ("payload_json_valid", models.BooleanField(default=False)),
                ("source_date_from", models.DateField(blank=True, null=True)),
                ("provenance", models.JSONField(default=dict)),
                ("provider", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="archive_receipts", to="provider_data.provider",
                )),
                ("task", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="receipts", to="provider_data.providerarchivetask",
                )),
            ],
        ),
        migrations.CreateModel(
            name="ProviderArchiveEntityObservation",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True,
                    serialize=False, verbose_name="ID",
                )),
                ("entity_type", models.CharField(db_index=True, max_length=40)),
                ("external_id", models.CharField(db_index=True, max_length=128)),
                ("source_pointer", models.CharField(max_length=255)),
                ("observed_at", models.DateTimeField(db_index=True)),
                ("data", models.JSONField(default=dict)),
                ("provider", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="archive_entities", to="provider_data.provider",
                )),
                ("receipt", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="entity_observations",
                    to="provider_data.providerarchivereceipt",
                )),
            ],
        ),
        migrations.AddConstraint(
            model_name="providerarchiveentityobservation",
            constraint=models.UniqueConstraint(
                fields=("receipt", "entity_type", "external_id", "source_pointer"),
                name="uniq_arch_entity_receipt",
            ),
        ),
        migrations.AddIndex(
            model_name="providerarchiveentityobservation",
            index=models.Index(
                fields=("provider", "entity_type", "external_id", "observed_at"),
                name="arch_entity_lookup_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="providerarchivetask",
            constraint=models.UniqueConstraint(
                fields=("provider", "request_hash"), name="uniq_provider_archive_request",
            ),
        ),
        migrations.AddIndex(
            model_name="providerarchivetask",
            index=models.Index(
                fields=("provider", "status", "not_before", "priority"),
                name="provider_archive_due_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="providerarchivereceipt",
            index=models.Index(
                fields=("provider", "endpoint", "observed_at"),
                name="provider_arch_endpoint_idx",
            ),
        ),
    ]
