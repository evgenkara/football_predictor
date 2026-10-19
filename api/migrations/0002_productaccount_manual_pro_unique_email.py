"""Protect cross-client identity: one normalized email maps to one user.

Fails safely on legacy duplicates: never merge or delete real user accounts.
Auth uses the default Django auth.User in this project (auth_user table).
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("api", "0001_product_accounts_and_favorites"),
    ]

    operations = [
        migrations.AddField(
            model_name="productaccount",
            name="manual_pro_granted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        # PostgreSQL and SQLite both support functional/partial indexes.
        # Empty email addresses on existing legacy accounts are exempt; all
        # new registrations must provide email. TRIM+LOWER matches form clean.
        migrations.RunSQL(
            sql=(
                "CREATE UNIQUE INDEX magicscore_auth_email_normalized_uniq "
                "ON auth_user (LOWER(TRIM(email))) "
                "WHERE TRIM(email) <> ''"
            ),
            reverse_sql=(
                "DROP INDEX IF EXISTS magicscore_auth_email_normalized_uniq"
            ),
        ),
    ]
