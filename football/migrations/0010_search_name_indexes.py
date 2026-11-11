from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("football", "0009_retire_sofascore_canonical_fields")]

    operations = [
        migrations.AlterField(
            model_name="team",
            name="name",
            field=models.CharField(db_index=True, max_length=255),
        ),
        migrations.AlterField(
            model_name="team",
            name="short_name",
            field=models.CharField(blank=True, db_index=True, max_length=255),
        ),
        migrations.AlterField(
            model_name="tournament",
            name="name",
            field=models.CharField(db_index=True, max_length=255),
        ),
    ]
