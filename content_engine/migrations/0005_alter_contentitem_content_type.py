from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("content_engine", "0004_alter_contentitem_content_type"),
    ]

    operations = [
        migrations.AlterField(
            model_name="contentitem",
            name="content_type",
            field=models.CharField(
                choices=[
                    ("match_preview", "Match preview"),
                    ("prediction_of_day", "Prediction of the day"),
                    ("post_match_recap", "Post-match recap"),
                    ("stat_battle", "Stat battle"),
                    ("weekend_radar", "Weekend radar"),
                    ("round_in_60", "Round in 60"),
                    ("daily_top_matches", "Daily top matches"),
                    ("data_story", "Data story"),
                ],
                max_length=32,
            ),
        ),
    ]
