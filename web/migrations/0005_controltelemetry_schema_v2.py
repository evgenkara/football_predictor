from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("web", "0004_controltelemetrysnapshot")]

    operations = [
        migrations.RemoveConstraint(
            model_name="controltelemetrysnapshot",
            name="control_schema_v1",
        ),
        migrations.AddConstraint(
            model_name="controltelemetrysnapshot",
            constraint=models.CheckConstraint(
                condition=models.Q(schema_version__in=(1, 2)),
                name="control_schema_v1_v2",
            ),
        ),
    ]
