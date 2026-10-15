"""Make million-row archive queue acquisition index-backed without blocking writes.

The archive workers use:
    WHERE provider_id=? AND status IN ('pending','retry')
      AND not_before <= NOW()
    ORDER BY priority, not_before, id LIMIT 1

The existing (provider,status,not_before,priority) index cannot provide that
order across two statuses. Build the replacement CONCURRENTLY so live/raw
collection and Product Sync continue. Keep the old index for other queries.
"""
from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("provider_data", "0009_provider_product_entity"),
    ]

    operations = [
        AddIndexConcurrently(
            model_name="providerarchivetask",
            index=models.Index(
                fields=("provider", "priority", "not_before", "id"),
                name="provider_arch_pick_idx",
                condition=models.Q(status__in=("pending", "retry")),
            ),
        ),
    ]
