"""Full-fidelity archival transport. Independent of canonical projections.

Every HTTP observation gets one immutable wire row, including duplicates,
HTTP errors and empty JSON. All provider-native fields remain in gzip bytes.
Queue cursors are mutable; archival receipts are append-only.
"""
from django.db import models
from django.utils import timezone


class ProviderArchiveTask(models.Model):
    provider = models.ForeignKey(
        "provider_data.Provider", on_delete=models.PROTECT,
        related_name="archive_tasks",
    )
    request_hash = models.CharField(max_length=64)
    endpoint = models.CharField(max_length=500)
    params = models.JSONField(default=dict)
    source_since = models.DateField(null=True, blank=True)
    resource_kind = models.CharField(max_length=40, blank=True)
    resource_id = models.CharField(max_length=128, blank=True)
    priority = models.IntegerField(default=100)
    refresh_seconds = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=16, default="pending", db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    not_before = models.DateTimeField(default=timezone.now, db_index=True)
    last_observed_at = models.DateTimeField(null=True, blank=True)
    last_http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("provider", "request_hash"),
            name="uniq_provider_archive_request",
        )]
        indexes = [
            models.Index(
                fields=("provider", "status", "not_before", "priority"),
                name="provider_archive_due_idx",
            ),
            # Matches _acquire(): WHERE provider + pending/retry,
            # ORDER BY priority, not_before, pk LIMIT 1.
            # An unfiltered (provider,status,not_before,priority) index
            # forces a full-table scan and top-N sort at million-row scale.
            models.Index(
                fields=("provider", "priority", "not_before", "id"),
                name="provider_arch_pick_idx",
                condition=models.Q(status__in=("pending", "retry")),
            ),
        ]


class ProviderArchiveReceipt(models.Model):
    provider = models.ForeignKey(
        "provider_data.Provider", on_delete=models.PROTECT,
        related_name="archive_receipts",
    )
    task = models.ForeignKey(
        ProviderArchiveTask, on_delete=models.PROTECT,
        related_name="receipts",
    )
    observed_at = models.DateTimeField(default=timezone.now, db_index=True)
    endpoint = models.CharField(max_length=500)
    params = models.JSONField(default=dict)
    method = models.CharField(max_length=8, default="GET")
    http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    raw_body_gzip = models.BinaryField(default=bytes)
    raw_body_size = models.PositiveBigIntegerField(default=0)
    raw_sha256 = models.CharField(max_length=64)
    content_type = models.CharField(max_length=120, blank=True)
    response_headers = models.JSONField(default=dict)
    elapsed_ms = models.PositiveIntegerField(default=0)
    transport_error = models.TextField(blank=True)
    payload_json_valid = models.BooleanField(default=False)
    source_date_from = models.DateField(null=True, blank=True)
    # Do not pretend that a retrospective fetch was observed on source_date.
    provenance = models.JSONField(default=dict)

    class Meta:
        indexes = [models.Index(
            fields=("provider", "endpoint", "observed_at"),
            name="provider_arch_endpoint_idx",
        )]

    def body_bytes(self):
        import gzip
        return gzip.decompress(bytes(self.raw_body_gzip))

    def json(self):
        import json
        return json.loads(self.body_bytes())


class ProviderArchiveEntityObservation(models.Model):
    """Searchable JSON projection: all source attributes, never a fixed schema.

    This index is additive. The authoritative response is still the wire
    receipt. Club/player/referee/venue values stay provider-native.
    """
    provider = models.ForeignKey(
        "provider_data.Provider", on_delete=models.PROTECT,
        related_name="archive_entities",
    )
    receipt = models.ForeignKey(
        ProviderArchiveReceipt, on_delete=models.PROTECT,
        related_name="entity_observations",
    )
    entity_type = models.CharField(max_length=40, db_index=True)
    external_id = models.CharField(max_length=128, db_index=True)
    source_pointer = models.CharField(max_length=255)
    observed_at = models.DateTimeField(db_index=True)
    data = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("receipt", "entity_type", "external_id", "source_pointer"),
            name="uniq_arch_entity_receipt",
        )]
        indexes = [models.Index(
            fields=("provider", "entity_type", "external_id", "observed_at"),
            name="arch_entity_lookup_idx",
        )]


class ProviderArchiveDayUsage(models.Model):
    """Atomic UTC-day charges for archive requests and shared live ceiling.

    scope='live_all' protects the combined 500/day live allowance across
    both providers. Each provider has its own observed upstream remaining.
    These are actual attempted HTTP requests, including timeouts and 429.
    """
    day = models.DateField(db_index=True)
    scope = models.CharField(max_length=40)
    requests = models.PositiveIntegerField(default=0)
    live_requests = models.PositiveIntegerField(default=0)
    upstream_limit = models.PositiveIntegerField(null=True, blank=True)
    upstream_remaining = models.PositiveIntegerField(null=True, blank=True)
    source_observed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("day", "scope"), name="uniq_arch_day_scope",
        )]
