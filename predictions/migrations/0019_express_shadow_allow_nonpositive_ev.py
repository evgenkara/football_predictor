from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        (
            "predictions",
            "0018_magicscoretelegramdelivery_prediction_message_id",
        ),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="magicscoreexpresspick",
            name="express_pick_positive_ev",
        ),
        migrations.RemoveConstraint(
            model_name="magicscoreexpressleg",
            name="express_leg_positive_ev",
        ),
    ]
