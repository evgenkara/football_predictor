import hashlib
from pathlib import Path
import tempfile

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import TestCase
from PIL import Image, ImageDraw

from content_engine.assets.resolver import MissingTeamCrest, resolve_team_crests
from content_engine.assets.service import (
    CrestIngestionError,
    CrestReplacementRequired,
    register_team_crest,
)
from content_engine.assets.validation import normalize_crest_image
from content_engine.models import TeamCrestAsset
from football.models import Team


class TeamCrestFixtureMixin:
    def setUp(self):
        self.home = Team.objects.create(name="North City")
        self.away = Team.objects.create(name="South United")
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.asset_root = self.root / "assets"

    def tearDown(self):
        self.temporary.cleanup()

    def image(self, name, *, size=(240, 360), mode="RGBA", image_format="PNG", color=None):
        path = self.root / name
        selected = color or ((20, 180, 240, 220) if mode == "RGBA" else (20, 180, 240))
        image = Image.new(mode, size, selected)
        image.save(path, format=image_format)
        return path

    def register(self, team, path, **overrides):
        values = {
            "team": team,
            "source_path": path,
            "source_name": "synthetic-test",
            "source_reference": "generated fixture",
            "usage_approved": True,
            "asset_root": self.asset_root,
        }
        values.update(overrides)
        return register_team_crest(**values)


class TeamCrestAssetModelTests(TeamCrestFixtureMixin, TestCase):
    def test_references_canonical_team_without_provider_identity(self):
        asset = self.register(self.home, self.image("home.png"))
        fields = {field.name for field in TeamCrestAsset._meta.get_fields()}
        self.assertEqual(asset.team, self.home)
        self.assertNotIn("provider_id", fields)
        self.assertNotIn("sofascore_id", fields)

    def test_path_hash_dimensions_and_safe_approval_default_are_validated(self):
        valid = {
            "team": self.home,
            "status": TeamCrestAsset.Status.READY,
            "artifact_path": "team-crests/1/" + "a" * 64 + ".png",
            "artifact_sha256": "a" * 64,
            "mime_type": "image/png",
            "width": 512,
            "height": 512,
            "source_name": "test",
        }
        asset = TeamCrestAsset(**valid)
        asset.full_clean()
        self.assertFalse(asset.usage_approved)
        for field, value in (
            ("artifact_path", "../escape.png"),
            ("artifact_sha256", "bad"),
            ("width", 0),
            ("height", 0),
        ):
            candidate = TeamCrestAsset(**{**valid, field: value})
            with self.subTest(field=field), self.assertRaises(ValidationError):
                candidate.full_clean()

    def test_only_one_current_crest_per_team(self):
        self.register(self.home, self.image("first.png"))
        with self.assertRaises((ValidationError, IntegrityError)):
            TeamCrestAsset.objects.create(
                team=self.home,
                status=TeamCrestAsset.Status.READY,
                artifact_path="team-crests/duplicate.png",
                artifact_sha256="b" * 64,
                mime_type="image/png",
                width=512,
                height=512,
                source_name="duplicate",
            )


class TeamCrestIngestionTests(TeamCrestFixtureMixin, TestCase):
    def test_png_ingests_with_transparency_and_normalized_hash(self):
        source = self.root / "transparent.png"
        image = Image.new("RGBA", (200, 400), (0, 0, 0, 0))
        ImageDraw.Draw(image).rectangle((20, 20, 180, 380), fill=(0, 220, 255, 220))
        image.save(source)
        asset = self.register(self.home, source)
        stored = self.asset_root / asset.artifact_path
        self.assertEqual((asset.mime_type, asset.width, asset.height), ("image/png", 512, 512))
        self.assertEqual(asset.artifact_sha256, hashlib.sha256(stored.read_bytes()).hexdigest())
        with Image.open(stored) as normalized:
            self.assertEqual(normalized.mode, "RGBA")
            self.assertEqual(normalized.getpixel((0, 0))[3], 0)
            bbox = normalized.getbbox()
            self.assertAlmostEqual((bbox[2] - bbox[0]) / (bbox[3] - bbox[1]), 161 / 361, places=2)

    def test_jpeg_and_webp_normalize_to_png(self):
        for suffix, image_format in (("jpg", "JPEG"), ("webp", "WEBP")):
            with self.subTest(image_format=image_format):
                team = Team.objects.create(name=f"Team {suffix}")
                asset = self.register(
                    team,
                    self.image(f"source.{suffix}", mode="RGB", image_format=image_format),
                )
                with Image.open(self.asset_root / asset.artifact_path) as stored:
                    self.assertEqual((stored.format, stored.mode), ("PNG", "RGBA"))

    def test_identical_ingest_is_idempotent_and_different_requires_replace(self):
        first_path = self.image("first.png", color=(20, 180, 240, 220))
        first = self.register(self.home, first_path)
        second = self.register(self.home, first_path, source_name="not-mutated")
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(second.source_name, "synthetic-test")
        different = self.image("different.png", color=(220, 30, 180, 220))
        with self.assertRaises(CrestReplacementRequired):
            self.register(self.home, different)
        replaced = self.register(self.home, different, replace=True)
        self.assertEqual(first.pk, replaced.pk)
        self.assertNotEqual(first.artifact_sha256, replaced.artifact_sha256)

    def test_remote_corrupt_and_unsafe_dimensions_are_rejected(self):
        corrupt = self.root / "corrupt.png"
        corrupt.write_bytes(b"not an image")
        huge = self.image("huge.png", size=(8193, 1))
        for source in ("https://example.invalid/crest.png", "data:image/png;base64,AAAA", corrupt, huge):
            with self.subTest(source=source), self.assertRaises(CrestIngestionError):
                self.register(self.home, source)

    def test_normalization_does_not_upscale_tiny_artwork(self):
        normalized = normalize_crest_image(self.image("tiny.png", size=(20, 10)))
        left, top, right, bottom = normalized.artwork_bounds
        self.assertEqual((right - left, bottom - top), (20, 10))


class TeamCrestResolutionTests(TeamCrestFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.home_asset = self.register(self.home, self.image("home.png"))
        self.away_asset = self.register(self.away, self.image("away.png", color=(220, 30, 180, 220)))

    def resolve(self):
        return resolve_team_crests(
            home_team_id=self.home.pk,
            away_team_id=self.away.pk,
            asset_root=self.asset_root,
        )

    def test_both_approved_ready_crests_resolve(self):
        bundle = self.resolve()
        self.assertEqual(bundle.home_crest.sha256, self.home_asset.artifact_sha256)
        self.assertEqual(bundle.away_crest.sha256, self.away_asset.artifact_sha256)

    def test_missing_home_or_away_fails_controlled(self):
        self.home_asset.delete()
        with self.assertRaisesRegex(MissingTeamCrest, "home"):
            self.resolve()
        self.home_asset = self.register(self.home, self.image("home-again.png"))
        self.away_asset.delete()
        with self.assertRaisesRegex(MissingTeamCrest, "away"):
            self.resolve()

    def test_unapproved_and_non_ready_assets_are_rejected(self):
        for changes in (
            {"usage_approved": False},
            {"status": TeamCrestAsset.Status.INVALID},
            {"status": TeamCrestAsset.Status.ARCHIVED},
        ):
            TeamCrestAsset.objects.filter(pk=self.home_asset.pk).update(**changes)
            with self.subTest(changes=changes), self.assertRaises(MissingTeamCrest):
                self.resolve()
            TeamCrestAsset.objects.filter(pk=self.home_asset.pk).update(
                usage_approved=True,
                status=TeamCrestAsset.Status.READY,
            )

    def test_tampering_and_path_traversal_are_rejected(self):
        path = self.asset_root / self.home_asset.artifact_path
        path.write_bytes(path.read_bytes() + b"tampered")
        with self.assertRaisesRegex(MissingTeamCrest, "hash"):
            self.resolve()
        path.write_bytes((self.asset_root / self.away_asset.artifact_path).read_bytes())
        TeamCrestAsset.objects.filter(pk=self.home_asset.pk).update(
            artifact_path="../escape.png"
        )
        with self.assertRaisesRegex(MissingTeamCrest, "unsafe"):
            self.resolve()
