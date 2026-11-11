from django.db import migrations, models


def populate_player_search_names(apps, schema_editor):
    Entity = apps.get_model("provider_data", "ProviderProductEntity")
    rows = Entity.objects.filter(
        provider_slug="api_football", entity_type="player",
    ).only("pk", "data").iterator(chunk_size=500)
    batch = []
    for row in rows:
        data = row.data if isinstance(row.data, dict) else {}
        player = data.get("player") if isinstance(data.get("player"), dict) else data

        def normalize(key):
            return " ".join(str(player.get(key) or "").casefold().split())[:255]

        row.search_name = normalize("name")
        row.search_first_name = normalize("firstname")
        row.search_last_name = normalize("lastname")
        batch.append(row)
        if len(batch) >= 500:
            Entity.objects.bulk_update(
                batch, ("search_name", "search_first_name", "search_last_name"),
                batch_size=500,
            )
            batch.clear()
    if batch:
        Entity.objects.bulk_update(
            batch, ("search_name", "search_first_name", "search_last_name"),
            batch_size=500,
        )


class Migration(migrations.Migration):
    dependencies = [("provider_data", "0010_archive_queue_pick_index")]
    operations = [
        migrations.AddField(
            model_name="providerproductentity", name="search_name",
            field=models.CharField(blank=True, db_index=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="providerproductentity", name="search_first_name",
            field=models.CharField(blank=True, db_index=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="providerproductentity", name="search_last_name",
            field=models.CharField(blank=True, db_index=True, default="", max_length=255),
        ),
        migrations.RunPython(populate_player_search_names, migrations.RunPython.noop),
    ]
