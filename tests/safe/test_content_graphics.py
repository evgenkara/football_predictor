import ast
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import socket
import subprocess
import tempfile
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from PIL import Image, ImageDraw

from content_engine.assets.resolver import resolve_team_crests
from content_engine.assets.service import register_team_crest
from content_engine.graphics.layout import (
    build_match_preview_layout,
    build_prediction_card_layout,
)
from content_engine.graphics.models import GraphicSurface
from content_engine.graphics.presentation import (
    GRAPHIC_FORMAT_PROFILES,
    GRAPHIC_PRESENTATION_PROFILES,
    get_graphic_presentation_profile,
)
from content_engine.graphics.renderer import (
    GRAPHIC_FORMAT_ADAPTERS,
    RENDERER_NAME,
    RENDERER_VERSION,
    GraphicRenderError,
    render_graphic,
)
from content_engine.graphics.validation import (
    validate_match_preview_card,
    validate_prediction_card,
)
from content_engine.models import ContentItem, GraphicRender
from football.models import Match, Season, Team, Tournament
from predictions.services.snapshots import MARKETS_SCHEMA_V1, create_prediction_snapshot


class GraphicSurfaceTests(SimpleTestCase):
    def test_surface_registry_is_exact_and_immutable(self):
        self.assertEqual(
            tuple((surface.value, profile.spec.width, profile.spec.height) for surface, profile in GRAPHIC_PRESENTATION_PROFILES.items()),
            (("post", 1080, 1350), ("story", 1080, 1920)),
        )
        with self.assertRaises(TypeError):
            GRAPHIC_PRESENTATION_PROFILES[GraphicSurface.POST] = None

    def test_arbitrary_surface_or_dimensions_are_rejected(self):
        for value in ("landscape", "1080x1080", (1080, 1350), None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                get_graphic_presentation_profile(value)

        model = GraphicRender(
            render_key="graphic:invalid-dimensions",
            content_item_id=1,
            surface=GraphicRender.Surface.POST,
            artifact_path="artifacts/content/graphics/test.png",
            width=999,
            height=999,
            sha256="a" * 64,
            file_size_bytes=1,
            renderer_name=RENDERER_NAME,
            renderer_version=RENDERER_VERSION,
        )
        with self.assertRaises(ValidationError):
            model.clean()

    def test_graphics_module_has_no_video_audio_or_provider_dependency(self):
        root = Path(__file__).resolve().parents[2] / "content_engine" / "graphics"
        forbidden = (
            "content_engine.audio",
            "content_engine.rendering.ffmpeg",
            "content_engine.rendering.motion",
            "content_engine.rendering.scenes",
            "data_collector",
        )
        for source_path in sorted(root.glob("*.py")):
            tree = ast.parse(source_path.read_text(encoding="utf-8"))
            imports = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imports.append(node.module)
            with self.subTest(source=source_path.name):
                self.assertFalse(
                    any(name.startswith(prefix) for name in imports for prefix in forbidden)
                )


class PredictionCardFixtureMixin:
    def setUp(self):
        super().setUp()
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.asset_root = self.root / "assets"
        self.home = Team.objects.create(name="Arsenal")
        self.away = Team.objects.create(name="Chelsea")
        self.tournament = Tournament.objects.create(
            name="Premier League",
            country_code="GB",
        )
        self.season = Season.objects.create(
            tournament=self.tournament,
            name="2026/27",
        )
        self.kickoff = datetime(2026, 9, 5, 16, 30, tzinfo=timezone.utc)
        self.match = Match.objects.create(
            home_team=self.home,
            away_team=self.away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=self.kickoff,
            status="scheduled",
        )
        self.snapshot = self.create_snapshot("pinned", probability=0.67)
        self.register_crests()
        self.item = self.create_item()

    def tearDown(self):
        self.temporary.cleanup()
        super().tearDown()

    def create_snapshot(self, suffix, *, probability):
        return create_prediction_snapshot(
            match=self.match,
            model_run_key=f"graphic-test:{self.match.pk}:{suffix}",
            model_name="graphic_test",
            model_version="1.0",
            feature_version="graphic.v1",
            calibration_version=None,
            generated_at=self.kickoff - timedelta(hours=2),
            data_cutoff_at=self.kickoff - timedelta(hours=3),
            training_cutoff_at=None,
            training_dataset_id="",
            code_revision="graphic-test",
            artifact_version="",
            artifact_hash="",
            markets_schema_version=MARKETS_SCHEMA_V1,
            markets={
                "match_result": {
                    "home": probability,
                    "draw": round((1 - probability) * 0.6, 6),
                    "away": round((1 - probability) * 0.4, 6),
                }
            },
        )

    def _crest_source(self, name, color, letter):
        path = self.root / name
        image = Image.new("RGBA", (320, 320), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.ellipse((24, 24, 296, 296), fill=color, outline=(250, 253, 255, 255), width=12)
        draw.text((160, 160), letter, anchor="mm", fill=(255, 255, 255, 255))
        image.save(path, format="PNG", optimize=False, compress_level=9)
        return path

    def register_crests(self):
        for team, name, color, letter in (
            (self.home, "home.png", (21, 156, 220, 255), "H"),
            (self.away, "away.png", (174, 63, 219, 255), "A"),
        ):
            register_team_crest(
                team=team,
                source_path=self._crest_source(name, color, letter),
                source_name="synthetic-test",
                source_reference="generated fixture",
                usage_approved=True,
                asset_root=self.asset_root,
            )

    def payload(self, **overrides):
        match_values = {
            "id": self.match.pk,
            "home_team": self.home.name,
            "away_team": self.away.name,
            "tournament": self.tournament.name,
            "country_code": "GB",
            "kickoff_at": self.kickoff.isoformat().replace("+00:00", "Z"),
        }
        match_values.update(overrides.pop("match", {}))
        payload = {
            "version": "content.v1",
            "content_type": "prediction_of_day",
            "generator": {"name": "deterministic_template", "version": "fc003.v1"},
            "match": match_values,
            "prediction": {
                "snapshot_id": self.snapshot.pk,
                "signals": [
                    {
                        "market": "match_result",
                        "label": "Arsenal win",
                        "probability": 0.67,
                        "separation": 0.472,
                    }
                ],
            },
            "narrative": {
                "hook": "Arsenal face Chelsea in Premier League.",
                "sections": [
                    {"kind": "primary_signal", "text": "Arsenal win at 67%.", "facts": []}
                ],
            },
            "cta": {"text": "See the full match analysis in Magicscore."},
        }
        payload.update(overrides)
        return payload

    def create_item(self, *, key="prediction-of-day:graphic-test", payload=None, **overrides):
        values = {
            "content_key": key,
            "content_type": ContentItem.ContentType.PREDICTION_OF_DAY,
            "status": ContentItem.Status.READY,
            "primary_match": self.match,
            "prediction_snapshot": self.snapshot,
            "title": "Arsenal vs Chelsea — Magicscore Prediction",
            "hook": "Arsenal face Chelsea in Premier League.",
            "script_text": "Magicscore makes Arsenal win the primary signal at 67%. See the full analysis in Magicscore.",
            "structured_payload": payload or self.payload(),
            "payload_version": "content.v1",
        }
        values.update(overrides)
        return ContentItem.objects.create(**values)

    def render(self, surface, **kwargs):
        return render_graphic(
            self.item,
            surface=surface,
            artifact_root=self.root,
            asset_root=self.asset_root,
            **kwargs,
        )

    def layout(self, *, surface=GraphicSurface.POST, item=None):
        content = validate_prediction_card(item or self.item)
        profile = get_graphic_presentation_profile(surface)
        image = Image.new("RGB", (profile.spec.width, profile.spec.height))
        return build_prediction_card_layout(content, profile, ImageDraw.Draw(image))


class PredictionCardRenderTests(PredictionCardFixtureMixin, TestCase):
    def test_post_dimensions_and_decodable_png(self):
        result = self.render(GraphicSurface.POST)
        with Image.open(result.path) as image:
            self.assertEqual((image.format, image.mode, image.size), ("PNG", "RGB", (1080, 1350)))
        self.assertEqual((result.width, result.height, result.format), (1080, 1350, "png"))

    def test_story_dimensions_and_decodable_png(self):
        result = self.render(GraphicSurface.STORY)
        with Image.open(result.path) as image:
            self.assertEqual((image.format, image.mode, image.size), ("PNG", "RGB", (1080, 1920)))
        self.assertEqual((result.width, result.height), (1080, 1920))

    def test_repeated_render_is_byte_and_metadata_idempotent(self):
        first = self.render(GraphicSurface.POST)
        first_bytes = first.path.read_bytes()
        second = self.render(GraphicSurface.POST)
        self.assertEqual(first, second)
        self.assertEqual(first_bytes, second.path.read_bytes())
        self.assertEqual(hashlib.sha256(first_bytes).hexdigest(), first.sha256)
        self.assertEqual(first.file_size_bytes, len(first_bytes))
        self.assertEqual(GraphicRender.objects.count(), 1)

    def test_prediction_of_day_is_supported_and_third_format_fails_closed(self):
        self.assertEqual(self.render(GraphicSurface.POST).content_key, self.item.content_key)
        unsupported = self.create_item(
            key="graphic:unsupported",
            content_type=ContentItem.ContentType.STAT_BATTLE,
        )
        with self.assertRaisesRegex(GraphicRenderError, "do not support"):
            render_graphic(
                unsupported,
                artifact_root=self.root,
                asset_root=self.asset_root,
            )

    def test_exact_pinned_snapshot_survives_newer_snapshot(self):
        newer = self.create_snapshot("newer", probability=0.79)
        with CaptureQueriesContext(connection) as queries:
            result = self.render(GraphicSurface.POST)
        sql = " ".join(query["sql"].lower() for query in queries.captured_queries)
        self.assertEqual(result.prediction_snapshot_id, self.snapshot.pk)
        self.assertNotEqual(result.prediction_snapshot_id, newer.pk)
        self.assertNotIn("predictions_predictionpublication", sql)

    def test_rendering_never_opens_a_network_socket(self):
        with patch.object(socket, "socket", side_effect=AssertionError("network access")):
            result = self.render(GraphicSurface.POST)
        self.assertTrue(result.path.is_file())

    def test_missing_approved_crest_is_controlled(self):
        self.away.content_crest_asset.delete()
        with self.assertRaisesRegex(GraphicRenderError, "MissingTeamCrest"):
            self.render(GraphicSurface.POST)
        self.assertEqual(GraphicRender.objects.count(), 0)

    def test_result_and_persistence_include_complete_artifact_contract(self):
        result = self.render(GraphicSurface.STORY)
        stored = GraphicRender.objects.get(pk=result.graphic_render_id)
        self.assertEqual(result.renderer_name, RENDERER_NAME)
        self.assertEqual(result.renderer_version, RENDERER_VERSION)
        self.assertEqual(result.sha256, stored.sha256)
        self.assertEqual(result.file_size_bytes, stored.file_size_bytes)
        self.assertTrue(result.artifact_path.startswith("artifacts/content/graphics/"))

    def test_artifact_path_cannot_escape_authorized_root(self):
        for path in ("../escape.png", "/tmp/escape.png", "artifacts/content/demo.png"):
            with self.subTest(path=path), self.assertRaisesRegex(GraphicRenderError, "safe PNG path"):
                self.render(GraphicSurface.POST, artifact_path=path)

    def test_custom_demo_path_overwrite_is_idempotent(self):
        logical = "artifacts/content/graphics/demo/test-card.png"
        first = self.render(GraphicSurface.POST, artifact_path=logical)
        second = self.render(GraphicSurface.POST, artifact_path=logical)
        self.assertEqual(first.sha256, second.sha256)
        self.assertEqual(first.path.read_bytes(), second.path.read_bytes())

    def test_graphic_render_locks_pinned_provenance(self):
        self.render(GraphicSurface.POST)
        replacement = self.create_snapshot("replacement", probability=0.71)
        self.item.prediction_snapshot = replacement
        with self.assertRaises(ValidationError):
            self.item.save()


class PredictionCardLayoutTests(PredictionCardFixtureMixin, TestCase):
    def test_required_content_is_structurally_present(self):
        layout = self.layout()
        self.assertEqual(layout.text("home_team"), "ARSENAL")
        self.assertEqual(layout.text("away_team"), "CHELSEA")
        self.assertEqual(layout.text("prediction_label"), "ARSENAL WIN")
        self.assertEqual(layout.text("probability"), "67%")
        self.assertEqual(layout.text("competition"), "PREMIER LEAGUE")
        self.assertEqual(layout.text("brand"), "MAGICSCORE")
        self.assertIn("Magicscore", layout.text("cta"))

    def test_all_content_geometry_stays_inside_surface_safe_bounds(self):
        for surface in GraphicSurface:
            layout = self.layout(surface=surface)
            safe = layout.profile.spec.safe_bounds
            for key, bounds in layout.bounds():
                with self.subTest(surface=surface, key=key):
                    self.assertGreaterEqual(bounds.left, safe.left)
                    self.assertGreaterEqual(bounds.top, safe.top)
                    self.assertLessEqual(bounds.right, safe.right)
                    self.assertLessEqual(bounds.bottom, safe.bottom)

    def test_long_team_names_fit_without_crop(self):
        self.item.structured_payload["match"]["home_team"] = "Borussia Mönchengladbach"
        self.item.structured_payload["match"]["away_team"] = "Wolverhampton Wanderers"
        self.item.save()
        for surface in GraphicSurface:
            layout = self.layout(surface=surface)
            for key in ("home_team", "away_team"):
                element = next(item for item in layout.text_elements if item.key == key)
                self.assertLessEqual(len(element.fit.lines), 2)
                self.assertGreaterEqual(element.fit.font_size, 28)

    def test_normal_team_names_remain_prominent(self):
        for surface in GraphicSurface:
            layout = self.layout(surface=surface)
            for key in ("home_team", "away_team"):
                element = next(item for item in layout.text_elements if item.key == key)
                self.assertGreaterEqual(element.fit.font_size, 46)

    def test_newline_and_control_character_contamination_fails(self):
        for value in ("Paris\nSaint-Germain", "Paris\tSaint-Germain", "Paris\x00Saint-Germain"):
            payload = self.payload(match={"home_team": value})
            item = self.create_item(key=f"control:{len(ContentItem.objects.all())}", payload=payload)
            with self.subTest(value=repr(value)), self.assertRaisesRegex(GraphicRenderError, "control"):
                render_graphic(
                    item,
                    artifact_root=self.root,
                    asset_root=self.asset_root,
                )

    def test_post_and_story_use_distinct_compositions(self):
        post = get_graphic_presentation_profile(GraphicSurface.POST)
        story = get_graphic_presentation_profile(GraphicSurface.STORY)
        post_probability_ratio = post.probability_bounds.top / post.spec.height
        story_probability_ratio = story.probability_bounds.top / story.spec.height
        self.assertNotEqual(post_probability_ratio, story_probability_ratio)
        self.assertNotEqual(post.prediction_panel.height, story.prediction_panel.height)

    def test_generated_graphic_path_is_git_ignored(self):
        result = self.render(GraphicSurface.POST)
        completed = subprocess.run(
            ["git", "check-ignore", result.artifact_path],
            cwd=Path(__file__).resolve().parents[2],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)


class MatchPreviewCardFixtureMixin(PredictionCardFixtureMixin):
    def setUp(self):
        super().setUp()
        self.context_text = (
            "The match is scheduled in Premier League on 5 September 2026 at 16:30 UTC."
        )
        self.signal_text = (
            "Magicscore gives Arsenal win a model probability of 67%."
        )
        self.item.content_type = ContentItem.ContentType.MATCH_PREVIEW
        self.item.title = "Arsenal vs Chelsea — Match Preview"
        self.item.hook = "Arsenal face Chelsea in Premier League."
        self.item.script_text = (
            f"{self.item.hook} {self.context_text} {self.signal_text} "
            "See the full match analysis in Magicscore."
        )
        self.item.structured_payload = self.preview_payload()
        self.item.save()

    def preview_payload(self, *, with_prediction=True, match=None):
        match_values = {
            "id": self.match.pk,
            "home_team": self.home.name,
            "away_team": self.away.name,
            "tournament": self.tournament.name,
            "country_code": "GB",
            "kickoff_at": self.kickoff.isoformat().replace("+00:00", "Z"),
        }
        match_values.update(match or {})
        sections = [
            {
                "kind": "hook",
                "text": "Arsenal face Chelsea in Premier League.",
                "facts": [{"name": "fixture", "value": "Arsenal vs Chelsea"}],
            },
            {
                "kind": "context",
                "text": self.context_text,
                "facts": [{"name": "tournament", "value": match_values["tournament"]}],
            },
        ]
        payload = {
            "version": "content.v1",
            "content_type": "match_preview",
            "generator": {"name": "deterministic_template", "version": "fc003.v1"},
            "match": match_values,
            "narrative": {
                "hook": "Arsenal face Chelsea in Premier League.",
                "sections": sections,
            },
            "cta": {"text": "See the full match analysis in Magicscore."},
        }
        if with_prediction:
            payload["prediction"] = {
                "snapshot_id": self.snapshot.pk,
                "signals": [
                    {
                        "market": "match_result",
                        "label": "Arsenal win",
                        "probability": 0.67,
                        "separation": 0.472,
                    }
                ],
            }
            sections.append(
                {
                    "kind": "primary_signal",
                    "text": self.signal_text,
                    "facts": [
                        {"name": "prediction_signal", "value": "Arsenal win"}
                    ],
                }
            )
        sections.append(
            {
                "kind": "cta",
                "text": "See the full match analysis in Magicscore.",
                "facts": [],
            }
        )
        return payload

    def layout(self, *, surface=GraphicSurface.POST, item=None):
        content = validate_match_preview_card(item or self.item)
        profile = get_graphic_presentation_profile(
            surface,
            content_type=ContentItem.ContentType.MATCH_PREVIEW,
        )
        image = Image.new("RGB", (profile.spec.width, profile.spec.height))
        return build_match_preview_layout(content, profile, ImageDraw.Draw(image))


class MatchPreviewCardRenderTests(MatchPreviewCardFixtureMixin, TestCase):
    def test_match_preview_is_registered_alongside_prediction_card(self):
        self.assertEqual(
            tuple(GRAPHIC_FORMAT_ADAPTERS),
            ("prediction_of_day", "match_preview"),
        )
        self.assertEqual(
            self.render(GraphicSurface.POST).content_key,
            self.item.content_key,
        )

    def test_post_and_story_are_exact_decodable_pngs(self):
        for surface, expected_size in (
            (GraphicSurface.POST, (1080, 1350)),
            (GraphicSurface.STORY, (1080, 1920)),
        ):
            with self.subTest(surface=surface):
                result = self.render(surface)
                with Image.open(result.path) as image:
                    image.load()
                    self.assertEqual(
                        (image.format, image.mode, image.size),
                        ("PNG", "RGB", expected_size),
                    )

    def test_repeated_render_is_byte_and_hash_deterministic(self):
        first = self.render(GraphicSurface.STORY)
        second = self.render(GraphicSurface.STORY)
        value = first.path.read_bytes()
        self.assertEqual(first, second)
        self.assertEqual(value, second.path.read_bytes())
        self.assertEqual(first.sha256, hashlib.sha256(value).hexdigest())
        self.assertEqual(GraphicRender.objects.count(), 1)

    def test_renderer_reloads_persisted_content_item(self):
        self.item.structured_payload["match"]["id"] = 999999
        result = self.render(GraphicSurface.POST)
        self.assertTrue(result.path.is_file())

    def test_payload_match_identity_mismatch_fails(self):
        payload = self.preview_payload(match={"id": self.match.pk + 1000})
        ContentItem.objects.filter(pk=self.item.pk).update(structured_payload=payload)
        with self.assertRaisesRegex(GraphicRenderError, "match.id must match"):
            self.render(GraphicSurface.POST)

    def test_optional_snapshot_must_match_exact_persisted_prediction(self):
        payload = self.preview_payload()
        payload["prediction"]["snapshot_id"] = self.snapshot.pk + 1000
        ContentItem.objects.filter(pk=self.item.pk).update(structured_payload=payload)
        with self.assertRaisesRegex(GraphicRenderError, "snapshot must match"):
            self.render(GraphicSurface.POST)

    def test_preview_without_prediction_renders_no_model_signal(self):
        self.item.prediction_snapshot = None
        self.item.structured_payload = self.preview_payload(with_prediction=False)
        self.item.save()
        content = validate_match_preview_card(self.item)
        self.assertIsNone(content.prediction_snapshot_id)
        self.assertEqual(tuple(fact.kind for fact in content.preview_facts), ("context",))
        self.assertTrue(self.render(GraphicSurface.POST).path.is_file())

    def test_render_queries_no_prediction_publication_and_opens_no_socket(self):
        newer = self.create_snapshot("newer-preview", probability=0.79)
        with patch.object(socket, "socket", side_effect=AssertionError("network access")):
            with CaptureQueriesContext(connection) as queries:
                result = self.render(GraphicSurface.POST)
        sql = " ".join(query["sql"].lower() for query in queries.captured_queries)
        self.assertEqual(result.prediction_snapshot_id, self.snapshot.pk)
        self.assertNotEqual(result.prediction_snapshot_id, newer.pk)
        self.assertNotIn("predictions_predictionpublication", sql)

    def test_missing_preview_crest_is_a_controlled_failure(self):
        self.home.content_crest_asset.delete()
        with self.assertRaisesRegex(GraphicRenderError, "MissingTeamCrest"):
            self.render(GraphicSurface.POST)
        self.assertEqual(GraphicRender.objects.count(), 0)

    def test_prediction_and_preview_render_identities_cannot_collide(self):
        preview = self.render(GraphicSurface.POST)
        prediction_item = self.create_item(key="prediction:same-match:identity")
        prediction = render_graphic(
            prediction_item,
            surface=GraphicSurface.POST,
            artifact_root=self.root,
            asset_root=self.asset_root,
        )
        self.assertNotEqual(preview.render_key, prediction.render_key)
        self.assertNotEqual(preview.sha256, prediction.sha256)


class MatchPreviewCardLayoutTests(MatchPreviewCardFixtureMixin, TestCase):
    def test_required_content_and_exact_persisted_facts_are_present(self):
        layout = self.layout()
        self.assertEqual(layout.text("brand"), "MAGICSCORE")
        self.assertEqual(layout.text("title"), "MATCH PREVIEW")
        self.assertEqual(layout.text("competition"), "PREMIER LEAGUE")
        self.assertEqual(layout.text("kickoff"), "5 Sep • 16:30 UTC")
        self.assertEqual(layout.text("home_team"), "ARSENAL")
        self.assertEqual(layout.text("away_team"), "CHELSEA")
        self.assertEqual(layout.text("versus"), "VS")
        self.assertEqual(layout.text("preview_fact_0"), self.context_text)
        self.assertEqual(layout.text("preview_fact_1"), self.signal_text)
        self.assertIn("Magicscore", layout.text("cta"))
        self.assertEqual(
            tuple(element.key for element in layout.crest_elements),
            ("home_crest", "away_crest"),
        )

    def test_all_regions_stay_inside_each_surface_safe_bounds(self):
        for surface in GraphicSurface:
            layout = self.layout(surface=surface)
            safe = layout.profile.spec.safe_bounds
            for key, bounds in layout.bounds():
                with self.subTest(surface=surface, key=key):
                    self.assertGreaterEqual(bounds.left, safe.left)
                    self.assertGreaterEqual(bounds.top, safe.top)
                    self.assertLessEqual(bounds.right, safe.right)
                    self.assertLessEqual(bounds.bottom, safe.bottom)
            panel_regions = (
                ("preview_panel", layout.profile.preview_panel),
                *tuple(
                    (f"preview_fact_region_{index}", bounds)
                    for index, bounds in enumerate(layout.profile.preview_fact_bounds)
                ),
            )
            for key, bounds in panel_regions:
                with self.subTest(surface=surface, key=key):
                    self.assertGreaterEqual(bounds.left, safe.left)
                    self.assertGreaterEqual(bounds.top, safe.top)
                    self.assertLessEqual(bounds.right, safe.right)
                    self.assertLessEqual(bounds.bottom, safe.bottom)

    def test_required_long_team_and_tournament_names_fit_without_clipping(self):
        cases = (
            ("Borussia Mönchengladbach", "Wolverhampton Wanderers"),
            ("Paris Saint-Germain", "Wolverhampton Wanderers"),
        )
        for index, (home_name, away_name) in enumerate(cases):
            payload = self.preview_payload(
                match={
                    "home_team": home_name,
                    "away_team": away_name,
                    "tournament": (
                        "International Champions Invitational Qualification League"
                    ),
                }
            )
            payload["narrative"]["sections"][1]["text"] = (
                "The match is scheduled in International Champions Invitational "
                "Qualification League on 5 September 2026 at 16:30 UTC."
            )
            item = self.item if index == 0 else self.create_item(key="preview:long:2")
            item.content_type = ContentItem.ContentType.MATCH_PREVIEW
            item.title = "Long fixture — Match Preview"
            item.structured_payload = payload
            item.save()
            for surface in GraphicSurface:
                layout = self.layout(surface=surface, item=item)
                for key in ("home_team", "away_team", "competition"):
                    element = next(e for e in layout.text_elements if e.key == key)
                    self.assertGreaterEqual(element.fit.font_size, 20)

    def test_control_characters_fail_safely(self):
        for index, value in enumerate(
            ("Paris\nSaint-Germain", "Paris\tSaint-Germain", "Paris\x00Saint-Germain")
        ):
            payload = self.preview_payload(match={"home_team": value})
            item = self.create_item(key=f"preview:control:{index}")
            item.content_type = ContentItem.ContentType.MATCH_PREVIEW
            item.title = "Control fixture — Match Preview"
            item.structured_payload = payload
            item.save()
            with self.subTest(value=repr(value)), self.assertRaisesRegex(
                GraphicRenderError, "control"
            ):
                render_graphic(
                    item,
                    artifact_root=self.root,
                    asset_root=self.asset_root,
                )

    def test_match_preview_profiles_are_visually_and_structurally_distinct(self):
        for surface in GraphicSurface:
            prediction = get_graphic_presentation_profile(surface)
            preview = get_graphic_presentation_profile(
                surface,
                content_type=ContentItem.ContentType.MATCH_PREVIEW,
            )
            self.assertNotEqual(prediction.key, preview.key)
            self.assertNotEqual(prediction.visual.key, preview.visual.key)
            self.assertNotEqual(
                prediction.central_hierarchy,
                preview.central_hierarchy,
            )
            self.assertNotEqual(
                prediction.home_crest_bounds,
                preview.home_crest_bounds,
            )
        self.assertNotEqual(
            GRAPHIC_FORMAT_PROFILES["match_preview"][GraphicSurface.POST].central_hierarchy,
            GRAPHIC_FORMAT_PROFILES["match_preview"][GraphicSurface.STORY].central_hierarchy,
        )
