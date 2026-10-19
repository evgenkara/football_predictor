from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0001_product_accounts_and_favorites")]

    operations = [
        migrations.AddField(
            model_name="productaccount",
            name="manual_pro_access",
            field=models.BooleanField(default=False),
        ),
    ]
