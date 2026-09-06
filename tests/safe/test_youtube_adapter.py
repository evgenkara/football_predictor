"""YT-001B blockers resolved in B1; still not adapter acceptance tests."""
from dataclasses import fields
from unittest.mock import patch

from django.test import SimpleTestCase

from content_engine.delivery.errors import AdapterPermanentError
from content_engine.delivery.youtube.client import YouTubeRequest
from content_engine.delivery.youtube.config import YouTubeConfig
from content_engine.models import PublicationJob
from content_engine.services.publications import PublicationPackage, build_publication_package


class YouTubeAdapterMetadataBlockerTests(SimpleTestCase):
    def test_package_builder_carries_governed_title_and_visibility(self):
        caption = "Exact approved headline\n\nExact description. #Magicscore"
        job = PublicationJob(
            pk=17, destination=PublicationJob.Destination.YOUTUBE,
            placement=PublicationJob.Placement.SHORT,
            media_kind=PublicationJob.MediaKind.VIDEO,
            status=PublicationJob.Status.APPROVED,
            title_text="Governed title", visibility="unlisted",
            caption_text=caption, publication_key="synthetic-publication-key",
        )
        path = "artifacts/content/renders/synthetic/video.mp4"
        # Isolate persistence and pin validation; exercise the real package mapper.
        with patch.object(PublicationJob.objects, "get", return_value=job), patch(
            "content_engine.services.publications._assert_artifact_unchanged",
            return_value=(None, {}, (path,), None),
        ):
            package = build_publication_package(job)
        self.assertEqual(package.destination, PublicationJob.Destination.YOUTUBE)
        self.assertEqual(package.caption, caption)
        self.assertEqual(package.artifact_paths, (path,))
        names = {field.name for field in fields(PublicationPackage)}
        self.assertTrue({"title", "visibility"} <= names)
        self.assertTrue({"description", "privacy_status", "metadata"}.isdisjoint(names))
        self.assertEqual(package.title, "Governed title")
        self.assertEqual(package.visibility, "unlisted")

    def test_existing_config_has_no_governed_publication_metadata(self):
        self.assertEqual(
            {field.name for field in fields(YouTubeConfig)},
            {"client_id", "client_secret", "refresh_token"},
        )

    def test_missing_privacy_cannot_construct_upload_request(self):
        with self.assertRaises(TypeError):
            YouTubeRequest(title="Synthetic title", description="Exact caption", video_bytes=b"MP4")
        for privacy in (None, "", "PRIVATE"):
            with self.subTest(privacy=privacy), self.assertRaises(AdapterPermanentError):
                YouTubeRequest(title="Synthetic title", description="Exact caption",
                               privacy_status=privacy, video_bytes=b"MP4")

    def test_valid_publication_caption_cannot_generally_be_used_as_title(self):
        # Captions permit newlines and lengths beyond YouTube's title limit.
        # Splitting/truncating would invent semantics absent from the package.
        for caption in ("Headline\n\nCall to action", "x" * 101):
            with self.subTest(caption=caption), self.assertRaises(AdapterPermanentError):
                YouTubeRequest(title=caption, description=caption,
                               privacy_status="private", video_bytes=b"MP4")
