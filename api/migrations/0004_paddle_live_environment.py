from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("api", "0003_paddle_sandbox_billing"),
    ]

    operations = [
        # Existing historical subscriptions and checkout intents are Sandbox.
        migrations.AddField(
            model_name="paddlecheckoutintent",
            name="environment",
            field=models.CharField(default="sandbox", max_length=12),
        ),
        migrations.AddField(
            model_name="paddlesubscription",
            name="environment",
            field=models.CharField(default="sandbox", max_length=12),
        ),
    ]
