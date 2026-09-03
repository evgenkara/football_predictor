"""Safe deterministic coverage for GC-004 Weekend Radar Carousel."""

import ast
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import socket
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from PIL import Image, ImageDraw

from content_engine.graphics.carousel.layout import (
    build_cover_layout,
    build_cta_layout,
    build_match_layout,
)
from content_engine.graphics.carousel.models import CarouselSlideRole
from content_engine.graphics.carousel.presentation import (
    CAROUSEL_PRESENTATION_PROFILES,
    get_carousel_presentation_profile,
)
from content_engine.graphics.carousel.renderer import (
    MANIFEST_VERSION,
    RENDERER_NAME,
    RENDERER_VERSION,
    CarouselRenderError,
    compose_weekend_radar_match,
    render_carousel,
)
from content_engine.graphics.carousel.validation import (
    validate_weekend_radar_carousel,
)
from content_engine.models import CarouselRender, CarouselSlideRender, ContentItem
from content_engine.generation import generate_weekend_radar_content
from content_engine.services.provenance import (
    MatchProvenanceInput,
    attach_match_provenance,
    ordered_match_provenance,
)
from tests.safe.test_weekend_radar import NOW, WeekendRadarFixtureMixin


class WeekendRadarCarouselFixtureMixin(WeekendRadarFixtureMixin):
    def generated(self, count=5, *, snapshots=True):
        matches = [self.match(index, tournament=index % 3) for index in range(count)]
        pinned = (
            [self.snapshot(match, suffix=f"carousel-{index}") for index, match in enumerate(matches)]
            if snapshots
            else []
        )
        selection = self.select()
        generated = generate_weekend_radar_content(
            selection,
            now=NOW,
            asset_root=self.asset_root,
        )
        return generated.content_item, tuple(matches), tuple(pinned)

    def render(self, item, **kwargs):
        return render_carousel(
            item,
            artifact_root=self.root,
            asset_root=self.asset_root,
            **kwargs,
        )

    def layouts(self, item):
        content = validate_weekend_radar_carousel(item)
        layouts = []
        cover = get_carousel_presentation_profile(CarouselSlideRole.COVER)
        image = Image.new("RGB", (1080, 1350))
        layouts.append(build_cover_layout(content, cover, ImageDraw.Draw(image)))
        for position, fixture in enumerate(reversed(content.matches), start=1):
            role = (
                CarouselSlideRole.TOP_FIXTURE
                if fixture.rank == 1
                else CarouselSlideRole.MATCH
            )
            profile = get_carousel_presentation_profile(role)
            image = Image.new("RGB", (1080, 1350))
            layouts.append(
                build_match_layout(
                    content, fixture, position, profile, ImageDraw.Draw(image)
                )
            )
        cta = get_carousel_presentation_profile(CarouselSlideRole.CTA)
        image = Image.new("RGB", (1080, 1350))
        layouts.append(
            build_cta_layout(content, len(content.matches) + 1, cta, ImageDraw.Draw(image))
        )
        return tuple(layouts)


class WeekendRadarCarouselStructureTests(WeekendRadarCarouselFixtureMixin, TestCase):
    def _assert_count(self, count, slide_count):
        item, _matches, _snapshots = self.generated(count)
        result = self.render(
            item,
            artifact_directory=f"artifacts/content/graphics/demo/structure-{count}",
        )
        self.assertEqual(result.slide_count, slide_count)
        self.assertEqual(result.slides[0].role, CarouselSlideRole.COVER)
        self.assertEqual(result.slides[-1].role, CarouselSlideRole.CTA)
        self.assertEqual(
            [slide.rank for slide in result.slides[1:-1]],
            list(range(count, 0, -1)),
        )
        self.assertEqual(result.slides[-2].role, CarouselSlideRole.TOP_FIXTURE)
        self.assertEqual(
            CarouselRender.objects.get(pk=result.carousel_render_id).slide_count,
            slide_count,
        )

    def test_three_matches_have_five_unpadded_slides(self):
        self._assert_count(3, 5)

    def test_four_matches_have_six_unpadded_slides(self):
        self._assert_count(4, 6)

    def test_five_matches_have_seven_unpadded_slides(self):
        self._assert_count(5, 7)

    def test_slide_paths_roles_and_manifest_are_ordered_and_complete(self):
        item, _matches, _snapshots = self.generated()
        result = self.render(
            item,
            artifact_directory="artifacts/content/graphics/demo/ordered-carousel",
        )
        self.assertEqual(
            [slide.path.name for slide in result.slides],
            [
                "00-cover.png",
                "01-rank-5.png",
                "02-rank-4.png",
                "03-rank-3.png",
                "04-rank-2.png",
                "05-rank-1.png",
                "06-cta.png",
            ],
        )
        manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], MANIFEST_VERSION)
        self.assertEqual(manifest["content_key"], item.content_key)
        self.assertEqual(manifest["content_item_id"], item.pk)
        self.assertEqual(manifest["carousel_format"], "weekend_radar")
        self.assertEqual(manifest["renderer_name"], RENDERER_NAME)
        self.assertEqual(manifest["renderer_version"], RENDERER_VERSION)
        self.assertEqual(manifest["slide_count"], 7)
        self.assertEqual(
            [entry["position"] for entry in manifest["slides"]], list(range(7))
        )
        self.assertEqual(
            [entry.get("rank") for entry in manifest["slides"]],
            [None, 5, 4, 3, 2, 1, None],
        )

    def test_all_slide_profiles_are_immutable_post_only_and_safe(self):
        self.assertEqual(
            tuple(profile.key for profile in CAROUSEL_PRESENTATION_PROFILES.values()),
            (
                "weekend_radar_cover.v1",
                "weekend_radar_match.v1",
                "weekend_radar_top_match.v1",
                "weekend_radar_cta.v1",
            ),
        )
        with self.assertRaises(TypeError):
            CAROUSEL_PRESENTATION_PROFILES[CarouselSlideRole.COVER] = None
        for profile in CAROUSEL_PRESENTATION_PROFILES.values():
            self.assertEqual((profile.spec.width, profile.spec.height), (1080, 1350))
            safe = profile.spec.safe_bounds
            for name, bounds in profile.regions:
                with self.subTest(profile=profile.key, name=name):
                    self.assertGreaterEqual(bounds.left, safe.left)
                    self.assertGreaterEqual(bounds.top, safe.top)
                    self.assertLessEqual(bounds.right, safe.right)
                    self.assertLessEqual(bounds.bottom, safe.bottom)


class WeekendRadarCarouselProvenanceTests(WeekendRadarCarouselFixtureMixin, TestCase):
    def test_exact_canonical_matches_and_pinned_snapshots_survive_new_publications(self):
        item, matches, pinned = self.generated()
        newer = self.snapshot(matches[0], suffix="newer-carousel")
        with patch.object(socket, "socket", side_effect=AssertionError("network access")):
            with CaptureQueriesContext(connection) as queries:
                result = self.render(item)
        sql = " ".join(query["sql"].lower() for query in queries.captured_queries)
        rows = tuple(ordered_match_provenance(item))
        by_rank = {rank: row for rank, row in enumerate(rows, start=1)}
        for slide in result.slides[1:-1]:
            self.assertEqual(slide.match_id, by_rank[slide.rank].match_id)
        self.assertEqual(
            [row.prediction_snapshot_id for row in rows], [snapshot.pk for snapshot in pinned]
        )
        self.assertNotEqual(rows[0].prediction_snapshot_id, newer.pk)
        self.assertNotIn("predictions_predictionpublication", sql)
        self.assertNotIn("football_matchstatistics", sql)
        self.assertNotIn("football_roundfacts", sql)

    def test_payload_or_provenance_order_mismatch_fails_before_persistence(self):
        item, _matches, _pinned = self.generated()
        changed = deepcopy(item.structured_payload)
        changed["weekend_radar"]["matches"][1]["match_id"] += 999
        item.structured_payload = changed
        item.save()
        with self.assertRaisesRegex(CarouselRenderError, "provenance"):
            self.render(item)
        self.assertFalse(CarouselRender.objects.exists())
        self.assertFalse(CarouselSlideRender.objects.exists())

    def test_carousel_render_locks_ordered_provenance(self):
        item, _matches, _pinned = self.generated()
        self.render(item)
        entries = [
            MatchProvenanceInput(row.match, row.prediction_snapshot)
            for row in reversed(tuple(ordered_match_provenance(item)))
        ]
        with self.assertRaises(ValidationError):
            attach_match_provenance(item, entries, require_pre_kickoff_snapshot=True)


class WeekendRadarCarouselOutputTests(WeekendRadarCarouselFixtureMixin, TestCase):
    def test_every_slide_is_rgb_png_with_exact_dimensions_hash_and_size(self):
        item, _matches, _pinned = self.generated()
        result = self.render(item)
        for slide in result.slides:
            with Image.open(slide.path) as image:
                image.load()
                self.assertEqual((image.format, image.mode, image.size), ("PNG", "RGB", (1080, 1350)))
            value = slide.path.read_bytes()
            self.assertEqual(slide.sha256, hashlib.sha256(value).hexdigest())
            self.assertEqual(slide.file_size_bytes, len(value))
            self.assertTrue(slide.artifact_path.startswith("artifacts/content/graphics/carousels/"))
        manifest_value = result.manifest_path.read_bytes()
        self.assertEqual(result.manifest_sha256, hashlib.sha256(manifest_value).hexdigest())
        self.assertEqual(result.manifest_file_size_bytes, len(manifest_value))

    def test_repeat_render_reuses_identical_bytes_manifest_key_and_metadata(self):
        item, _matches, _pinned = self.generated()
        first = self.render(item)
        slide_bytes = tuple(slide.path.read_bytes() for slide in first.slides)
        manifest_bytes = first.manifest_path.read_bytes()
        second = self.render(item)
        self.assertEqual(first, second)
        self.assertEqual(slide_bytes, tuple(slide.path.read_bytes() for slide in second.slides))
        self.assertEqual(manifest_bytes, second.manifest_path.read_bytes())
        self.assertEqual(CarouselRender.objects.count(), 1)
        self.assertEqual(CarouselSlideRender.objects.count(), 7)

    def test_unsafe_output_directory_and_conflicting_bytes_fail_closed(self):
        item, _matches, _pinned = self.generated()
        for directory in ("../escape", "/tmp/escape", "artifacts/content"):
            with self.subTest(directory=directory), self.assertRaisesRegex(
                CarouselRenderError, "safe directory"
            ):
                self.render(item, artifact_directory=directory)
        directory = "artifacts/content/graphics/demo/conflict-carousel"
        first = self.render(item, artifact_directory=directory)
        first.slides[0].path.write_bytes(b"different")
        with self.assertRaisesRegex(CarouselRenderError, "different bytes"):
            self.render(item, artifact_directory=directory)


class WeekendRadarCarouselFailureTests(WeekendRadarCarouselFixtureMixin, TestCase):
    def _assert_crest_failure(self, *, unsafe):
        item, _matches, _pinned = self.generated()
        asset = self.teams[7].content_crest_asset
        if unsafe:
            type(asset).objects.filter(pk=asset.pk).update(
                artifact_path="../unsafe-crest.png"
            )
        else:
            asset.delete()
        directory = f"artifacts/content/graphics/demo/crest-failure-{int(unsafe)}"
        with self.assertRaisesRegex(CarouselRenderError, "MissingTeamCrest"):
            self.render(item, artifact_directory=directory)
        self.assertFalse(CarouselRender.objects.exists())
        self.assertFalse(CarouselSlideRender.objects.exists())
        self.assertFalse((self.root / directory / "manifest.json").exists())

    def test_one_missing_crest_fails_the_whole_carousel(self):
        self._assert_crest_failure(unsafe=False)

    def test_one_unsafe_crest_fails_the_whole_carousel(self):
        self._assert_crest_failure(unsafe=True)

    def test_middle_slide_composition_failure_leaves_no_rows_or_final_files(self):
        item, _matches, _pinned = self.generated()
        original = compose_weekend_radar_match

        def fail_middle(content, fixture, position, profile, assets):
            if position == 3:
                raise RuntimeError("synthetic middle-slide failure")
            return original(content, fixture, position, profile, assets)

        directory = "artifacts/content/graphics/demo/middle-failure"
        with patch(
            "content_engine.graphics.carousel.renderer.compose_weekend_radar_match",
            side_effect=fail_middle,
        ), self.assertRaisesRegex(CarouselRenderError, "middle-slide"):
            self.render(item, artifact_directory=directory)
        self.assertFalse(CarouselRender.objects.exists())
        self.assertFalse(CarouselSlideRender.objects.exists())
        self.assertFalse((self.root / directory).exists())


class WeekendRadarCarouselContentLayoutTests(WeekendRadarCarouselFixtureMixin, TestCase):
    def test_required_cover_match_signal_top_and_cta_content_is_structurally_present(self):
        item, _matches, _pinned = self.generated()
        layouts = self.layouts(item)
        cover, *match_layouts, cta = layouts
        self.assertEqual(cover.text("brand"), "MAGICSCORE")
        self.assertEqual(cover.text("eyebrow"), "WEEKEND RADAR")
        self.assertEqual(cover.text("count"), "5 MATCHES")
        payload_by_rank = {
            entry["rank"]: entry
            for entry in item.structured_payload["weekend_radar"]["matches"]
        }
        for layout in match_layouts:
            persisted = payload_by_rank[layout.rank]
            self.assertEqual(layout.text("rank"), f"#{layout.rank}")
            self.assertEqual(layout.text("home_team"), persisted["home_team"].upper())
            self.assertEqual(layout.text("away_team"), persisted["away_team"].upper())
            self.assertEqual(layout.text("competition"), persisted["tournament"].upper())
            self.assertEqual(
                tuple(element.key for element in layout.crest_elements),
                ("home_crest", "away_crest"),
            )
            self.assertEqual(layout.text("signal"), persisted["optional_signal"]["label"].upper())
        self.assertEqual(match_layouts[-1].role, CarouselSlideRole.TOP_FIXTURE)
        self.assertEqual(match_layouts[-1].text("top_fixture"), "TOP FIXTURE")
        self.assertEqual(cta.text("brand"), "MAGICSCORE")
        self.assertIn("MAGICSCORE", cta.text("headline"))
        self.assertEqual(cta.text("cta"), item.structured_payload["cta"]["text"])

    def test_long_names_competition_and_signals_fit_inside_every_safe_region(self):
        self.teams[0].name = "Borussia Mönchengladbach"
        self.teams[0].save()
        self.teams[1].name = "Wolverhampton Wanderers"
        self.teams[1].save()
        self.teams[2].name = "Paris Saint-Germain"
        self.teams[2].save()
        self.tournaments[0].name = "International Premier Football Championship"
        self.tournaments[0].save()
        item, _matches, _pinned = self.generated()
        layouts = self.layouts(item)
        for layout in layouts:
            safe = layout.profile.spec.safe_bounds
            for key, bounds in layout.bounds():
                with self.subTest(position=layout.position, key=key):
                    self.assertGreaterEqual(bounds.left, safe.left)
                    self.assertGreaterEqual(bounds.top, safe.top)
                    self.assertLessEqual(bounds.right, safe.right)
                    self.assertLessEqual(bounds.bottom, safe.bottom)
            for element in layout.text_elements:
                self.assertGreaterEqual(element.fit.font_size, 17)

    def test_control_characters_fail_safely(self):
        item, _matches, _pinned = self.generated()
        changed = deepcopy(item.structured_payload)
        changed["weekend_radar"]["matches"][2]["optional_signal"]["label"] = "BTTS\tYES"
        item.structured_payload = changed
        item.save()
        with self.assertRaisesRegex(CarouselRenderError, "control"):
            self.render(item)

    def test_carousel_package_has_no_video_audio_or_provider_dependencies(self):
        root = Path(__file__).resolve().parents[2] / "content_engine" / "graphics" / "carousel"
        forbidden = (
            "content_engine.audio",
            "content_engine.rendering.ffmpeg",
            "content_engine.rendering.motion",
            "content_engine.rendering.scenes",
            "data_collector",
        )
        for source_path in sorted(root.glob("*.py")):
            imports = []
            for node in ast.walk(ast.parse(source_path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    imports.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imports.append(node.module)
            with self.subTest(source=source_path.name):
                self.assertFalse(
                    any(name.startswith(prefix) for name in imports for prefix in forbidden)
                )
