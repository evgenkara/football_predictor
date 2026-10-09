import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('football', '0009_retire_sofascore_canonical_fields'),
        ('provider_data', '0006_providermatchlineupobservation_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='ProviderEndpoint',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.SlugField(max_length=96)),
                ('capability', models.CharField(choices=[('fixtures', 'Fixtures'), ('results', 'Results'), ('odds', 'Odds'), ('team_match_stats', 'Team Match Statistics'), ('player_match_stats', 'Player Match Statistics'), ('historical_player_stats', 'Historical Player Statistics'), ('lineups', 'Lineups'), ('events', 'Events'), ('injuries', 'Injuries'), ('standings', 'Standings'), ('h2h', 'Head to Head'), ('team_identity', 'Team Identity'), ('player_identity', 'Player Identity'), ('tournament_identity', 'Tournament Identity'), ('season_identity', 'Season Identity'), ('prematch_context', 'Prematch Context')], db_index=True, max_length=40)),
                ('path_template', models.CharField(max_length=500)),
                ('quota_cost', models.PositiveIntegerField(default=1)),
                ('is_enabled', models.BooleanField(db_index=True, default=True)),
                ('retry_policy', models.JSONField(blank=True, default=dict)),
                ('metadata', models.JSONField(blank=True, default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('provider', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='endpoints', to='provider_data.provider')),
            ],
        ),
        migrations.CreateModel(
            name='ProviderCollectionTask',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('capability', models.CharField(choices=[('fixtures', 'Fixtures'), ('results', 'Results'), ('odds', 'Odds'), ('team_match_stats', 'Team Match Statistics'), ('player_match_stats', 'Player Match Statistics'), ('historical_player_stats', 'Historical Player Statistics'), ('lineups', 'Lineups'), ('events', 'Events'), ('injuries', 'Injuries'), ('standings', 'Standings'), ('h2h', 'Head to Head'), ('team_identity', 'Team Identity'), ('player_identity', 'Player Identity'), ('tournament_identity', 'Tournament Identity'), ('season_identity', 'Season Identity'), ('prematch_context', 'Prematch Context')], db_index=True, max_length=40)),
                ('lane', models.CharField(choices=[('live', 'Live'), ('prematch', 'Prematch'), ('historical', 'Historical backfill')], max_length=16)),
                ('dedupe_key', models.CharField(max_length=255)),
                ('request_params', models.JSONField(blank=True, default=dict)),
                ('due_at', models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ('freshness_deadline', models.DateTimeField(blank=True, null=True)),
                ('expected_gain', models.FloatField(default=0.0)),
                ('base_priority', models.PositiveSmallIntegerField(default=100)),
                ('status', models.CharField(choices=[('pending', 'Pending'), ('leased', 'Leased'), ('complete', 'Complete'), ('retry', 'Retry'), ('blocked', 'Blocked')], db_index=True, default='pending', max_length=16)),
                ('attempts', models.PositiveSmallIntegerField(default=0)),
                ('lease_owner', models.CharField(blank=True, max_length=128)),
                ('lease_until', models.DateTimeField(blank=True, db_index=True, null=True)),
                ('checkpoint', models.JSONField(blank=True, default=dict)),
                ('last_error', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('match', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='provider_collection_tasks', to='football.match')),
                ('provider', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='collection_tasks', to='provider_data.provider')),
                ('endpoint', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='collection_tasks', to='provider_data.providerendpoint')),
            ],
        ),
        migrations.CreateModel(
            name='ProviderQuotaPolicy',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=128)),
                ('lane', models.CharField(blank=True, choices=[('live', 'Live'), ('prematch', 'Prematch'), ('historical', 'Historical backfill')], help_text='Blank applies to all collection lanes.', max_length=16)),
                ('window_kind', models.CharField(choices=[('calendar_minute', 'Calendar minute'), ('calendar_hour', 'Calendar hour'), ('calendar_day', 'Calendar day'), ('rolling', 'Rolling window')], max_length=24)),
                ('limit_units', models.PositiveBigIntegerField(blank=True, null=True)),
                ('is_unlimited', models.BooleanField(default=False)),
                ('window_seconds', models.PositiveIntegerField(blank=True, null=True)),
                ('timezone_name', models.CharField(default='UTC', max_length=64)),
                ('reserve_units', models.PositiveBigIntegerField(default=0)),
                ('trust_headers', models.BooleanField(default=False)),
                ('header_mapping', models.JSONField(blank=True, default=dict)),
                ('is_enabled', models.BooleanField(db_index=True, default=True)),
                ('metadata', models.JSONField(blank=True, default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('endpoint', models.ForeignKey(blank=True, help_text='Blank applies to every endpoint for this provider.', null=True, on_delete=django.db.models.deletion.CASCADE, related_name='quota_policies', to='provider_data.providerendpoint')),
                ('provider', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='quota_policies', to='provider_data.provider')),
            ],
        ),
        migrations.CreateModel(
            name='ProviderQuotaWindow',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('window_start', models.DateTimeField(db_index=True)),
                ('window_end', models.DateTimeField(db_index=True)),
                ('configured_limit', models.PositiveBigIntegerField(blank=True, null=True)),
                ('used_units', models.PositiveBigIntegerField(default=0)),
                ('observed_remaining', models.PositiveBigIntegerField(blank=True, null=True)),
                ('status', models.CharField(choices=[('open', 'Open'), ('exhausted', 'Exhausted'), ('cooldown', 'Cooldown')], db_index=True, default='open', max_length=16)),
                ('cooldown_until', models.DateTimeField(blank=True, db_index=True, null=True)),
                ('metadata', models.JSONField(blank=True, default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('policy', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='windows', to='provider_data.providerquotapolicy')),
            ],
        ),
        migrations.CreateModel(
            name='ProviderRequestReservation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('lane', models.CharField(choices=[('live', 'Live'), ('prematch', 'Prematch'), ('historical', 'Historical backfill')], max_length=16)),
                ('idempotency_key', models.CharField(max_length=255)),
                ('attempt', models.PositiveSmallIntegerField(default=1)),
                ('cost_units', models.PositiveIntegerField()),
                ('is_critical', models.BooleanField(default=False)),
                ('status', models.CharField(choices=[('reserved', 'Reserved'), ('succeeded', 'Succeeded'), ('empty', 'Empty'), ('failed', 'Failed'), ('rate_limited', 'Rate limited'), ('abandoned', 'Abandoned')], db_index=True, default='reserved', max_length=16)),
                ('reserved_at', models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ('completed_at', models.DateTimeField(blank=True, null=True)),
                ('metadata', models.JSONField(blank=True, default=dict)),
                ('endpoint', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='request_reservations', to='provider_data.providerendpoint')),
                ('provider', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='request_reservations', to='provider_data.provider')),
            ],
        ),
        migrations.CreateModel(
            name='ProviderRequestMetric',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('http_status', models.PositiveSmallIntegerField(blank=True, null=True)),
                ('latency_ms', models.PositiveIntegerField(blank=True, null=True)),
                ('semantic_status', models.CharField(blank=True, choices=[('success', 'Success'), ('partial', 'Partial'), ('empty', 'Empty'), ('error', 'Error'), ('forbidden', 'Forbidden'), ('rate_limited', 'Rate Limited')], max_length=20)),
                ('response_size_bytes', models.PositiveBigIntegerField(blank=True, null=True)),
                ('error_code', models.CharField(blank=True, max_length=64)),
                ('response_headers', models.JSONField(blank=True, default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('reservation', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='metric', to='provider_data.providerrequestreservation')),
            ],
        ),
        migrations.CreateModel(
            name='ProviderQuotaDebit',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('units', models.PositiveIntegerField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('window', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='debits', to='provider_data.providerquotawindow')),
                ('reservation', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='debits', to='provider_data.providerrequestreservation')),
            ],
        ),
        migrations.AddIndex(
            model_name='providerendpoint',
            index=models.Index(fields=['provider', 'capability', 'is_enabled'], name='pdf_endpoint_cap_idx'),
        ),
        migrations.AddConstraint(
            model_name='providerendpoint',
            constraint=models.UniqueConstraint(fields=('provider', 'key'), name='pdf_unique_provider_endpoint'),
        ),
        migrations.AddIndex(
            model_name='providercollectiontask',
            index=models.Index(fields=['status', 'due_at', 'lane'], name='pdf_task_queue_idx'),
        ),
        migrations.AddConstraint(
            model_name='providercollectiontask',
            constraint=models.UniqueConstraint(fields=('provider', 'endpoint', 'dedupe_key'), name='pdf_unique_collection_task'),
        ),
        migrations.AddIndex(
            model_name='providerquotapolicy',
            index=models.Index(fields=['provider', 'endpoint', 'lane', 'is_enabled'], name='pdf_quota_policy_lookup_idx'),
        ),
        migrations.AddConstraint(
            model_name='providerquotapolicy',
            constraint=models.UniqueConstraint(fields=('provider', 'endpoint', 'name', 'lane'), name='pdf_unique_quota_policy'),
        ),
        migrations.AddConstraint(
            model_name='providerquotapolicy',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('is_unlimited', True), ('limit_units__isnull', True)), models.Q(('is_unlimited', False), ('limit_units__isnull', False)), _connector='OR'), name='pdf_quota_limit_shape'),
        ),
        migrations.AddConstraint(
            model_name='providerquotapolicy',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('window_kind', 'rolling'), _negated=True), ('window_seconds__isnull', False), _connector='OR'), name='pdf_rolling_window_seconds'),
        ),
        migrations.AddIndex(
            model_name='providerquotawindow',
            index=models.Index(fields=['policy', 'window_end'], name='pdf_quota_window_lookup_idx'),
        ),
        migrations.AddConstraint(
            model_name='providerquotawindow',
            constraint=models.UniqueConstraint(fields=('policy', 'window_start'), name='pdf_unique_quota_window'),
        ),
        migrations.AddIndex(
            model_name='providerrequestreservation',
            index=models.Index(fields=['provider', 'lane', 'reserved_at'], name='pdf_reservation_lane_idx'),
        ),
        migrations.AddConstraint(
            model_name='providerrequestreservation',
            constraint=models.UniqueConstraint(fields=('provider', 'endpoint', 'idempotency_key', 'attempt'), name='pdf_unique_request_reservation'),
        ),
        migrations.AddConstraint(
            model_name='providerquotadebit',
            constraint=models.UniqueConstraint(fields=('reservation', 'window'), name='pdf_unique_reservation_debit'),
        ),
    ]
