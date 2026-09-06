from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("content_engine", "0012_publicationjob_delivery_claim_token_and_more")]

    operations = [
        migrations.AddField(
            model_name="publicationjob",
            name="title_text",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="publicationjob",
            name="visibility",
            field=models.CharField(
                blank=True, default="", max_length=8,
                choices=[("private", "Private"), ("unlisted", "Unlisted"), ("public", "Public")],
            ),
        ),
    ]
