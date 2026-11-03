from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("web", "0005_controltelemetry_schema_v2")]

    operations = [
        migrations.RemoveConstraint(
            model_name="controltelemetrysnapshot",
            name="control_schema_v1_v2",
        ),
        migrations.AddConstraint(
            model_name="controltelemetrysnapshot",
            constraint=models.CheckConstraint(
                condition=models.Q(schema_version__in=(1, 2, 3)),
                name="control_schema_v1_v2_v3",
            ),
        ),
    ]
