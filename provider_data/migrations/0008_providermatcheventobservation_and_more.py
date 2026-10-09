import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('football', '0009_retire_sofascore_canonical_fields'),
        ('provider_data', '0007_providerendpoint_providercollectiontask_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='ProviderMatchEventObservation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('external_match_id', models.CharField(db_index=True, max_length=128)),
                ('external_event_id', models.CharField(blank=True, db_index=True, max_length=128)),
                ('normalization_version', models.CharField(db_index=True, max_length=32)),
                ('event_index', models.PositiveSmallIntegerField()),
                ('minute', models.PositiveSmallIntegerField(blank=True, db_index=True, null=True)),
                ('added_time', models.PositiveSmallIntegerField(blank=True, null=True)),
                ('event_type', models.CharField(db_index=True, max_length=40)),
                ('event_subtype', models.CharField(blank=True, max_length=80)),
                ('side', models.CharField(blank=True, max_length=8)),
                ('external_team_id', models.CharField(blank=True, max_length=128)),
                ('external_player_id', models.CharField(blank=True, max_length=128)),
                ('player_name', models.CharField(blank=True, max_length=255)),
                ('related_player_id', models.CharField(blank=True, max_length=128)),
                ('related_player_name', models.CharField(blank=True, max_length=255)),
                ('home_score', models.SmallIntegerField(blank=True, null=True)),
                ('away_score', models.SmallIntegerField(blank=True, null=True)),
                ('details', models.JSONField(blank=True, default=dict)),
                ('provenance', models.JSONField(blank=True, default=dict)),
                ('source_event_time', models.DateTimeField(blank=True, null=True)),
                ('source_available_at', models.DateTimeField(db_index=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name='ProviderNormalizationAttempt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('capability', models.CharField(choices=[('fixtures', 'Fixtures'), ('results', 'Results'), ('odds', 'Odds'), ('team_match_stats', 'Team Match Statistics'), ('player_match_stats', 'Player Match Statistics'), ('historical_player_stats', 'Historical Player Statistics'), ('lineups', 'Lineups'), ('events', 'Events'), ('injuries', 'Injuries'), ('standings', 'Standings'), ('h2h', 'Head to Head'), ('team_identity', 'Team Identity'), ('player_identity', 'Player Identity'), ('tournament_identity', 'Tournament Identity'), ('season_identity', 'Season Identity'), ('prematch_context', 'Prematch Context')], db_index=True, max_length=40)),
                ('normalization_version', models.CharField(db_index=True, max_length=32)),
                ('status', models.CharField(choices=[('success', 'Success'), ('partial', 'Partial'), ('empty', 'Empty'), ('rejected', 'Rejected'), ('error', 'Error')], db_index=True, max_length=16)),
                ('accepted_count', models.PositiveIntegerField(default=0)),
                ('rejected_count', models.PositiveIntegerField(default=0)),
                ('error', models.TextField(blank=True)),
                ('metadata', models.JSONField(blank=True, default=dict)),
                ('started_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('finished_at', models.DateTimeField(blank=True, null=True)),
            ],
        ),
        migrations.AddField(
            model_name='providermatchlineupobservation',
            name='provenance',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name='providermatchlineupobservation',
            name='source_available_at',
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.AddField(
            model_name='providermatchstatisticsobservation',
            name='provenance',
            field=models.JSONField(blank=True, default=dict, help_text='Per canonical field source/version/availability metadata.'),
        ),
        migrations.AddField(
            model_name='providermatchstatisticsobservation',
            name='source_available_at',
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.AlterField(
            model_name='providermatchlineupobservation',
            name='snapshot',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='normalized_lineup_versions', to='provider_data.providerrawsnapshot'),
        ),
        migrations.AlterField(
            model_name='providermatchstatisticsobservation',
            name='snapshot',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='normalized_statistics_versions', to='provider_data.providerrawsnapshot'),
        ),
        migrations.AddConstraint(
            model_name='providermatchlineupobservation',
            constraint=models.UniqueConstraint(fields=('snapshot', 'normalization_version'), name='pdf_unique_lineup_norm_version'),
        ),
        migrations.AddConstraint(
            model_name='providermatchstatisticsobservation',
            constraint=models.UniqueConstraint(fields=('snapshot', 'normalization_version'), name='pdf_unique_stats_norm_version'),
        ),
        migrations.AddField(
            model_name='providermatcheventobservation',
            name='match',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='provider_match_events', to='football.match'),
        ),
        migrations.AddField(
            model_name='providermatcheventobservation',
            name='provider',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='normalized_match_events', to='provider_data.provider'),
        ),
        migrations.AddField(
            model_name='providermatcheventobservation',
            name='snapshot',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='normalized_event_versions', to='provider_data.providerrawsnapshot'),
        ),
        migrations.AddField(
            model_name='providernormalizationattempt',
            name='snapshot',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='normalization_attempt_versions', to='provider_data.providerrawsnapshot'),
        ),
        migrations.AddIndex(
            model_name='providermatcheventobservation',
            index=models.Index(fields=['provider', 'match', 'event_type'], name='pdf_event_provider_match_idx'),
        ),
        migrations.AddConstraint(
            model_name='providermatcheventobservation',
            constraint=models.UniqueConstraint(fields=('snapshot', 'normalization_version', 'event_index'), name='pdf_unique_event_norm_row'),
        ),
        migrations.AddIndex(
            model_name='providernormalizationattempt',
            index=models.Index(fields=['capability', 'normalization_version', 'status'], name='pdf_norm_attempt_status_idx'),
        ),
        migrations.AddConstraint(
            model_name='providernormalizationattempt',
            constraint=models.UniqueConstraint(fields=('snapshot', 'capability', 'normalization_version'), name='pdf_unique_normalization_attempt'),
        ),
    ]
