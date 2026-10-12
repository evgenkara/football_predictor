from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        (
            "predictions",
            "0017_telegram_daily_official_report",
        ),
    ]

    operations = [
        migrations.AddField(
            model_name="magicscoretelegramdelivery",
            name="prediction_message_id",
            field=models.BigIntegerField(
                null=True,
                blank=True,
            ),
        ),
    ]
