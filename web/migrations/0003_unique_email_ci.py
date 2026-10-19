"""Case-insensitive unique account email (nonempty), including concurrent writes.

A database with legacy duplicate addresses intentionally fails instead of
silently reassigning account identities. Preflight duplicate check before
migration/deploy is required.
"""
from django.conf import settings
from django.db import migrations


def add_unique_email_index(apps, schema_editor):
    app_label, model_name = settings.AUTH_USER_MODEL.split(".")
    user = apps.get_model(app_label, model_name)
    table = schema_editor.quote_name(user._meta.db_table)
    schema_editor.execute(
        "CREATE UNIQUE INDEX magicscore_user_email_ci_uniq "
        f"ON {table} (LOWER(BTRIM(email))) "
        "WHERE BTRIM(email) <> ''"
    )


def remove_unique_email_index(apps, schema_editor):
    schema_editor.execute("DROP INDEX IF EXISTS magicscore_user_email_ci_uniq")


class Migration(migrations.Migration):
    dependencies = [
        ("web", "0002_wikimedia_player_enrichment"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [migrations.RunPython(
        add_unique_email_index, remove_unique_email_index,
    )]
