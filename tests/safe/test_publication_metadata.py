"""Governed snapshots and additive migration, using only isolated SQLite."""
from importlib import import_module
from dataclasses import FrozenInstanceError

from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.db.backends.sqlite3.base import DatabaseWrapper
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase, SimpleTestCase

from content_engine.models import ContentItem, PublicationJob
from content_engine.services.publications import (
    create_publication_job, build_publication_package, update_publication_metadata,
    submit_publication_job_for_review, schedule_publication_job,
)
from tests.safe.test_content_publications import PublicationFixtureMixin, NOW


class PublicationMetadataTests(PublicationFixtureMixin, TestCase):
    def setUp(self):
        self.item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "metadata")
        self.video = self.create_video(self.item, "metadata")

    def create(self, **kwargs):
        return create_publication_job(**dict(dict(content_item=self.item, artifact=self.video,
            destination="youtube", placement="short", visibility="private"), **kwargs))

    def test_instagram_and_facebook_defaults_unchanged(self):
        for destination in ("instagram", "facebook"):
            job = self.create(destination=destination, placement="reel", visibility=None)
            self.assertEqual((job.title_text, job.visibility), ("", ""))
            self.assertEqual(build_publication_package(self.approve(job)).caption, job.caption_text)
        self.assertEqual((PublicationJob().title_text, PublicationJob().visibility), ("", ""))

    def test_non_youtube_rejects_artificial_visibility(self):
        for destination in ("instagram", "facebook"):
            with self.subTest(destination=destination), self.assertRaises(ValidationError):
                self.create(destination=destination, placement="reel")

    def test_title_contract(self):
        for title in ("", "  ", "x" * 101, "<title>", "title\r", "title\n", "bad\x00", "\ud800"):
            with self.subTest(title=repr(title)), self.assertRaises(ValidationError):
                self.create(title_text=title)
        self.item.title = ""
        self.item.save()
        with self.assertRaises(ValidationError):
            self.create()

    def test_visibility_explicit_and_allowlisted(self):
        for visibility in (None, "", "PRIVATE", "friends"):
            with self.subTest(visibility=visibility), self.assertRaises(ValidationError):
                self.create(visibility=visibility)
        with self.assertRaises(ValidationError):
            create_publication_job(content_item=self.item, artifact=self.video,
                                   destination="youtube", placement="short")

    def test_all_visibilities_are_persisted_and_packaged(self):
        for visibility in ("private", "unlisted", "public"):
            item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, visibility)
            video = self.create_video(item, visibility)
            job = self.create(content_item=item, artifact=video, visibility=visibility)
            job.refresh_from_db()
            package = build_publication_package(self.approve(job))
            self.assertEqual(package.visibility, visibility)
            self.assertEqual(package.title, item.title)
            self.assertEqual(package.caption, job.caption_text)
            with self.assertRaises(FrozenInstanceError):
                package.title = "changed"

    def test_snapshot_survives_content_title_change(self):
        job = self.create()
        original = self.item.title
        job.refresh_from_db()
        self.assertEqual(job.title_text, original)
        self.item.title = "Later content title"
        self.item.save()
        self.assertEqual(build_publication_package(self.approve(job)).title, original)

    def test_explicit_override_and_caption_preserved(self):
        job = self.create(title_text="  Explicit title\t ", caption_text="Exact\ncaption")
        package = build_publication_package(self.approve(job))
        self.assertEqual(package.title, "  Explicit title\t ")
        self.assertEqual(package.caption, "Exact\ncaption")

    def test_metadata_service_edits_only_before_approval(self):
        job = self.create()
        for status in (PublicationJob.Status.DRAFT, PublicationJob.Status.READY_FOR_REVIEW):
            if status == PublicationJob.Status.READY_FOR_REVIEW:
                job = submit_publication_job_for_review(job)
            job = update_publication_metadata(job, title_text=str(status), visibility="unlisted")
            job.refresh_from_db()
            self.assertEqual((job.title_text, job.visibility), (str(status), "unlisted"))
        from content_engine.services.publications import approve_publication_job
        job = approve_publication_job(job, approved_at=NOW)
        with self.assertRaises(ValidationError):
            update_publication_metadata(job, title_text="changed", visibility="public")

    def test_metadata_edit_validation_is_atomic(self):
        job = self.create()
        with self.assertRaises(ValidationError):
            update_publication_metadata(job, title_text="new", visibility="")
        job.refresh_from_db()
        self.assertEqual((job.title_text, job.visibility), (self.item.title, "private"))

    def test_identity_locked_after_approval_and_scheduling(self):
        job = self.approve(self.create())
        for scheduled in (False, True):
            if scheduled:
                job = schedule_publication_job(job, scheduled_for=NOW)
            for field, value in (("title_text", "changed"), ("visibility", "public")):
                with self.subTest(scheduled=scheduled, field=field):
                    setattr(job, field, value)
                    with self.assertRaises(ValidationError):
                        job.save()
                    job.refresh_from_db()

    def test_metadata_locked_during_publishing_and_stale_service_edit(self):
        from content_engine.delivery.worker import claim_due_publication
        stale = self.create()
        job = schedule_publication_job(self.approve(stale), scheduled_for=NOW)
        claim_due_publication(job.pk, now=NOW)
        job.refresh_from_db()
        self.assertEqual(job.status, PublicationJob.Status.PUBLISHING)
        for field, value in (("title_text", "changed"), ("visibility", "public")):
            setattr(job, field, value)
            with self.assertRaises(ValidationError):
                job.save()
            job.refresh_from_db()
        with self.assertRaises(ValidationError):
            update_publication_metadata(stale, title_text="changed", visibility="public")

    def test_existing_intent_conflicts_and_idempotence(self):
        job = self.create()
        self.assertEqual(self.create().pk, job.pk)
        for changes in ({"title_text": "other"}, {"visibility": "public"}, {"caption_text": "other"}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.create(**changes)
        job.refresh_from_db()
        self.assertEqual((job.title_text, job.visibility), (self.item.title, "private"))


class PublicationMetadataMigrationTests(SimpleTestCase):
    def test_additive_migration_leaves_existing_row_blank(self):
        # A separate in-memory connection: no rollback migration on any existing DB.
        loader = MigrationLoader(None)
        before = loader.project_state([("content_engine", "0012_publicationjob_delivery_claim_token_and_more")])
        old_job = before.apps.get_model("content_engine", "PublicationJob")
        migration = import_module("content_engine.migrations.0013_publicationjob_governed_metadata").Migration
        self.assertEqual([type(op).__name__ for op in migration.operations], ["AddField", "AddField"])
        scratch = DatabaseWrapper(dict(connection.settings_dict, NAME=":memory:"), alias="metadata_migration")
        connections["metadata_migration"] = scratch
        try:
            scratch.ensure_connection()
            scratch.disable_constraint_checking()
            with scratch.schema_editor(atomic=False) as editor:
                editor.create_model(old_job)
            with scratch.cursor() as cursor:
                for table in ("content_engine_contentrender", "content_engine_graphicrender",
                              "content_engine_carouselrender"):
                    cursor.execute(f'CREATE TABLE {table} (id integer PRIMARY KEY)')
                cursor.execute('INSERT INTO content_engine_contentrender (id) VALUES (1)')
            instance = old_job(publication_key="old-intent", render_id=1, destination="youtube",
                               placement="short", media_kind="video", artifact_fingerprint="a" * 64,
                               caption_text="Old caption", created_at=NOW, updated_at=NOW)
            fields = [f for f in old_job._meta.local_fields if not f.primary_key]
            values = [f.get_db_prep_save(getattr(instance, f.attname), scratch) for f in fields]
            with scratch.cursor() as cursor:
                cursor.execute('INSERT INTO content_engine_publicationjob (' + ','.join(f.column for f in fields)
                               + ') VALUES (' + ','.join(['%s'] * len(fields)) + ')', values)
            for operation in migration.operations:
                after = before.clone()
                operation.state_forwards("content_engine", after)
                with scratch.schema_editor(atomic=False) as editor:
                    operation.database_forwards("content_engine", editor, before, after)
                before = after
            with scratch.cursor() as cursor:
                cursor.execute('SELECT title_text, visibility, caption_text FROM content_engine_publicationjob')
                self.assertEqual(cursor.fetchone(), ("", "", "Old caption"))
        finally:
            scratch.close()
            del connections["metadata_migration"]
