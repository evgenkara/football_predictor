from django.db import migrations, models


def mark_magicscore_admin(apps, schema_editor):
    Subscriber = apps.get_model(
        "predictions",
        "MagicscoreTelegramSubscriber",
    )

    Subscriber.objects.filter(pk=2).update(
        is_admin=True,
    )


def unmark_magicscore_admin(apps, schema_editor):
    Subscriber = apps.get_model(
        "predictions",
        "MagicscoreTelegramSubscriber",
    )

    Subscriber.objects.filter(pk=2).update(
        is_admin=False,
    )


class Migration(migrations.Migration):

    dependencies = [
        (
            "predictions",
            "0015_magicscore_express_v1",
        ),
    ]

    operations = [
        migrations.AddField(
            model_name="magicscoretelegramsubscriber",
            name="is_admin",
            field=models.BooleanField(
                db_index=True,
                default=False,
            ),
        ),
        migrations.RunPython(
            mark_magicscore_admin,
            unmark_magicscore_admin,
        ),
    ]
