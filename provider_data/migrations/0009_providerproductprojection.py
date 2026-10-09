import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('football', '0009_retire_sofascore_canonical_fields'),
        ('provider_data', '0008_providermatcheventobservation_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='ProviderProductProjection',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('capability', models.CharField(choices=[('fixtures', 'Fixtures'), ('results', 'Results'), ('odds', 'Odds'), ('team_match_stats', 'Team Match Statistics'), ('player_match_stats', 'Player Match Statistics'), ('historical_player_stats', 'Historical Player Statistics'), ('lineups', 'Lineups'), ('events', 'Events'), ('injuries', 'Injuries'), ('standings', 'Standings'), ('h2h', 'Head to Head'), ('team_identity', 'Team Identity'), ('player_identity', 'Player Identity'), ('tournament_identity', 'Tournament Identity'), ('season_identity', 'Season Identity'), ('prematch_context', 'Prematch Context')], db_index=True, max_length=40)),
                ('projection_version', models.CharField(db_index=True, max_length=32)),
                ('provider_slug', models.CharField(db_index=True, max_length=64)),
                ('normalization_version', models.CharField(blank=True, max_length=32)),
                ('source_snapshot_id', models.PositiveBigIntegerField(blank=True, null=True)),
                ('source_available_at', models.DateTimeField(db_index=True)),
                ('data_cutoff', models.DateTimeField(db_index=True)),
                ('payload', models.JSONField(default=dict)),
                ('content_sha256', models.CharField(db_index=True, max_length=64)),
                ('quality_status', models.CharField(db_index=True, default='accepted', max_length=20)),
                ('is_current', models.BooleanField(db_index=True, default=True)),
                ('projected_at', models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ('match', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='provider_product_projections', to='football.match')),
            ],
            options={
                'indexes': [models.Index(fields=['match', 'capability', 'is_current'], name='pdf_product_projection_idx'), models.Index(fields=['capability', 'source_available_at'], name='pdf_product_available_idx')],
                'constraints': [models.UniqueConstraint(fields=('match', 'capability', 'projection_version', 'content_sha256'), name='pdf_unique_product_projection')],
            },
        ),
    ]
