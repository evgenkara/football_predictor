from datetime import datetime, timedelta, timezone

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from content_engine.models import ContentItem, ContentMatchProvenance
from content_engine.services.items import create_content_item
from content_engine.services.provenance import (
    MatchProvenanceInput,
    attach_match_provenance,
    clear_match_provenance,
    ordered_match_provenance,
    validate_prediction_snapshot_provenance,
)
from football.models import Match, Season, Team, Tournament
from predictions.services.snapshots import MARKETS_SCHEMA_V1, create_prediction_snapshot


class MultiMatchProvenanceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.home = Team.objects.create(name="Multi Home")
        cls.away = Team.objects.create(name="Multi Away")
        cls.third = Team.objects.create(name="Multi Third")
        cls.tournament = Tournament.objects.create(name="Multi League")
        cls.season = Season.objects.create(tournament=cls.tournament, name="2026/27")
        cls.kickoff = datetime(2026, 9, 10, 18, 0, tzinfo=timezone.utc)
        cls.first_match = Match.objects.create(
            home_team=cls.home,
            away_team=cls.away,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=cls.kickoff,
            status="scheduled",
        )
        cls.second_match = Match.objects.create(
            home_team=cls.away,
            away_team=cls.third,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=cls.kickoff + timedelta(hours=3),
            status="scheduled",
        )

    def create_item(self, *, key="multi:test", status=ContentItem.Status.DRAFT):
        return create_content_item(
            content_key=key,
            content_type=ContentItem.ContentType.DAILY_TOP_MATCHES,
            status=status,
        )

    def create_snapshot(self, match, *, suffix="one", persisted_at=None):
        snapshot = create_prediction_snapshot(
            match=match,
            model_run_key=f"multi:{match.pk}:{suffix}",
            model_name="multi_test",
            model_version="1.0",
            feature_version="multi.v1",
            calibration_version=None,
            generated_at=match.start_timestamp - timedelta(hours=2),
            data_cutoff_at=match.start_timestamp - timedelta(hours=3),
            training_cutoff_at=None,
            training_dataset_id="",
            code_revision="multi-test-revision",
            artifact_version="",
            artifact_hash="",
            markets_schema_version=MARKETS_SCHEMA_V1,
            markets={"match_result": {"home": 0.5, "draw": 0.3, "away": 0.2}},
        )
        if persisted_at is not None:
            type(snapshot).objects.filter(pk=snapshot.pk).update(created_at=persisted_at)
            snapshot.refresh_from_db()
        return snapshot

    def test_ordered_entries_persist(self):
        item = self.create_item()

        rows = attach_match_provenance(
            item,
            [
                MatchProvenanceInput(match=self.first_match),
                MatchProvenanceInput(match=self.second_match),
            ],
        )

        self.assertEqual(len(rows), 2)
        self.assertEqual(ContentMatchProvenance.objects.count(), 2)

    def test_positions_are_assigned_deterministically(self):
        item = self.create_item()

        rows = attach_match_provenance(
            item,
            [
                MatchProvenanceInput(match=self.second_match),
                MatchProvenanceInput(match=self.first_match),
            ],
        )

        self.assertEqual(
            [(row.position, row.match_id) for row in rows],
            [(0, self.second_match.pk), (1, self.first_match.pk)],
        )

    def test_duplicate_position_is_rejected(self):
        item = self.create_item()
        ContentMatchProvenance.objects.create(
            content_item=item,
            match=self.first_match,
            position=0,
        )

        with self.assertRaises((ValidationError, IntegrityError)), transaction.atomic():
            ContentMatchProvenance.objects.create(
                content_item=item,
                match=self.second_match,
                position=0,
            )

    def test_duplicate_match_is_rejected(self):
        item = self.create_item()
        ContentMatchProvenance.objects.create(
            content_item=item,
            match=self.first_match,
            position=0,
        )

        with self.assertRaises((ValidationError, IntegrityError)), transaction.atomic():
            ContentMatchProvenance.objects.create(
                content_item=item,
                match=self.first_match,
                position=1,
            )

    def test_negative_position_is_rejected(self):
        with self.assertRaises((ValidationError, IntegrityError)), transaction.atomic():
            ContentMatchProvenance.objects.create(
                content_item=self.create_item(),
                match=self.first_match,
                position=-1,
            )

    def test_nullable_prediction_snapshot_is_supported(self):
        row = attach_match_provenance(
            self.create_item(),
            [MatchProvenanceInput(match=self.first_match)],
        )[0]

        self.assertIsNone(row.prediction_snapshot)

    def test_foreign_keys_use_canonical_models(self):
        snapshot = self.create_snapshot(self.first_match)
        row = attach_match_provenance(
            self.create_item(),
            [
                MatchProvenanceInput(
                    match=self.first_match,
                    prediction_snapshot=snapshot,
                )
            ],
        )[0]

        self.assertEqual(row.match, self.first_match)
        self.assertEqual(row.prediction_snapshot, snapshot)
        self.assertEqual(self.first_match.content_match_provenance.get(), row)

    def test_snapshot_for_same_match_is_accepted(self):
        snapshot = self.create_snapshot(self.first_match)

        rows = attach_match_provenance(
            self.create_item(),
            [MatchProvenanceInput(self.first_match, snapshot)],
        )

        self.assertEqual(rows[0].prediction_snapshot_id, snapshot.pk)

    def test_snapshot_for_another_match_is_rejected(self):
        snapshot = self.create_snapshot(self.second_match)

        with self.assertRaises(ValidationError):
            attach_match_provenance(
                self.create_item(),
                [MatchProvenanceInput(self.first_match, snapshot)],
            )

    def test_pre_kickoff_validator_accepts_valid_snapshot(self):
        snapshot = self.create_snapshot(
            self.first_match,
            persisted_at=self.first_match.start_timestamp - timedelta(minutes=1),
        )

        validate_prediction_snapshot_provenance(
            self.first_match,
            snapshot,
            require_pre_kickoff_snapshot=True,
        )

    def test_pre_kickoff_validator_rejects_post_kickoff_snapshot(self):
        snapshot = self.create_snapshot(
            self.first_match,
            persisted_at=self.first_match.start_timestamp + timedelta(minutes=1),
        )

        with self.assertRaises(ValidationError):
            validate_prediction_snapshot_provenance(
                self.first_match,
                snapshot,
                require_pre_kickoff_snapshot=True,
            )

    def test_one_invalid_entry_persists_no_rows(self):
        item = self.create_item()

        with self.assertRaises(ValidationError):
            attach_match_provenance(
                item,
                [
                    MatchProvenanceInput(self.first_match),
                    {"match": self.second_match},
                ],
            )

        self.assertFalse(item.match_provenance.exists())

    def test_duplicate_match_input_persists_no_rows(self):
        item = self.create_item()

        with self.assertRaises(ValidationError):
            attach_match_provenance(
                item,
                [
                    MatchProvenanceInput(self.first_match),
                    MatchProvenanceInput(self.first_match),
                ],
            )

        self.assertFalse(item.match_provenance.exists())

    def test_invalid_snapshot_match_pair_persists_no_rows(self):
        item = self.create_item()
        snapshot = self.create_snapshot(self.second_match)

        with self.assertRaises(ValidationError):
            attach_match_provenance(
                item,
                [MatchProvenanceInput(self.first_match, snapshot)],
            )

        self.assertFalse(item.match_provenance.exists())

    def test_invalid_replacement_preserves_existing_rows(self):
        item = self.create_item()
        attach_match_provenance(item, [MatchProvenanceInput(self.first_match)])
        wrong_snapshot = self.create_snapshot(self.first_match)

        with self.assertRaises(ValidationError):
            attach_match_provenance(
                item,
                [MatchProvenanceInput(self.second_match, wrong_snapshot)],
            )

        self.assertEqual(
            list(item.match_provenance.values_list("match_id", flat=True)),
            [self.first_match.pk],
        )

    def test_ready_lifecycle_permits_initial_attachment(self):
        item = self.create_item(status=ContentItem.Status.READY)

        rows = attach_match_provenance(
            item,
            [MatchProvenanceInput(self.first_match)],
        )

        self.assertEqual(len(rows), 1)

    def test_protected_lifecycle_prevents_replacement(self):
        item = self.create_item()
        snapshot = self.create_snapshot(self.first_match)
        attach_match_provenance(item, [MatchProvenanceInput(self.first_match)])
        item.status = ContentItem.Status.RENDERING
        item.save()

        with self.assertRaises(ValidationError):
            attach_match_provenance(
                item,
                [MatchProvenanceInput(self.first_match, snapshot)],
            )

        self.assertIsNone(item.match_provenance.get().prediction_snapshot_id)

    def test_protected_lifecycle_prevents_reorder(self):
        item = self.create_item()
        attach_match_provenance(
            item,
            [
                MatchProvenanceInput(self.first_match),
                MatchProvenanceInput(self.second_match),
            ],
        )
        item.status = ContentItem.Status.RENDERED
        item.save()

        with self.assertRaises(ValidationError):
            attach_match_provenance(
                item,
                [
                    MatchProvenanceInput(self.second_match),
                    MatchProvenanceInput(self.first_match),
                ],
            )

        self.assertEqual(
            list(item.match_provenance.values_list("match_id", flat=True)),
            [self.first_match.pk, self.second_match.pk],
        )

    def test_protected_lifecycle_prevents_supported_deletion(self):
        item = self.create_item()
        attach_match_provenance(item, [MatchProvenanceInput(self.first_match)])
        item.status = ContentItem.Status.PUBLISHED
        item.save()

        with self.assertRaises(ValidationError):
            clear_match_provenance(item)

        self.assertEqual(item.match_provenance.count(), 1)

    def test_ordered_helper_returns_position_order(self):
        item = self.create_item()
        attach_match_provenance(
            item,
            [
                MatchProvenanceInput(self.second_match),
                MatchProvenanceInput(self.first_match),
            ],
        )

        self.assertEqual(
            [row.match_id for row in ordered_match_provenance(item)],
            [self.second_match.pk, self.first_match.pk],
        )

    def test_ordered_helper_exposes_pinned_snapshots(self):
        first_snapshot = self.create_snapshot(self.first_match)
        second_snapshot = self.create_snapshot(self.second_match)
        item = self.create_item()
        attach_match_provenance(
            item,
            [
                MatchProvenanceInput(self.first_match, first_snapshot),
                MatchProvenanceInput(self.second_match, second_snapshot),
            ],
        )

        self.assertEqual(
            [row.prediction_snapshot for row in ordered_match_provenance(item)],
            [first_snapshot, second_snapshot],
        )

    def test_ordered_helper_has_bounded_related_query_behavior(self):
        first_snapshot = self.create_snapshot(self.first_match)
        second_snapshot = self.create_snapshot(self.second_match)
        item = self.create_item()
        attach_match_provenance(
            item,
            [
                MatchProvenanceInput(self.first_match, first_snapshot),
                MatchProvenanceInput(self.second_match, second_snapshot),
            ],
        )

        with self.assertNumQueries(1):
            facts = [
                (
                    row.match.home_team.name,
                    row.match.away_team.name,
                    row.match.tournament.name,
                    row.match.season.name,
                    row.prediction_snapshot.model_version,
                )
                for row in ordered_match_provenance(item)
            ]

        self.assertEqual(len(facts), 2)
