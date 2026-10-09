from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('provider_data', '0009_providerproductprojection'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='providerquotapolicy',
            name='pdf_unique_quota_policy',
        ),
        migrations.AddConstraint(
            model_name='providerquotapolicy',
            constraint=models.UniqueConstraint(fields=('provider', 'endpoint', 'name', 'lane'), name='pdf_unique_quota_policy', nulls_distinct=False),
        ),
    ]
