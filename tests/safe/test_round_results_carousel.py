"""Safe deterministic coverage for GC-005 Round Results Carousel."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import socket
import tempfile
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from PIL import Image, ImageDraw

from content_engine.graphics.carousel import (
    CarouselRenderError,
    registered_carousel_formats,
    render_carousel,
)
from content_engine.graphics.carousel.models import CarouselSlideRole
from content_engine.graphics.carousel.renderer import (
    MANIFEST_VERSION,
    RENDERER_NAME,
    RENDERER_VERSION,
    compose_round_results_board,
)
from content_engine.graphics.carousel.round_layout import (
    MAX_RESULT_ROWS_PER_SLIDE,
    build_highlights_layout,
    build_result_board_layout,
    build_round_cover_layout,
    build_round_summary_layout,
    governed_highlights,
    paginate_results,
)
from content_engine.graphics.carousel.round_presentation import (
    ROUND_RESULTS_PRESENTATION_PROFILES,
    get_round_results_profile,
)
from content_engine.graphics.carousel.validation import (
    validate_round_results_carousel,
)
from content_engine.models import (
    CarouselRender,
    CarouselSlideMatchProvenance,
    CarouselSlideRender,
    ContentItem,
)
from content_engine.services.provenance import ordered_match_provenance
from tests.safe.test_round_in_60 import RoundIn60FixtureMixin


TEN_RESULTS = (
    (4, 0),
    (3, 3),
    (2, 1),
    (0, 2),
    (1, 1),
    (3, 1),
    (0, 1),
    (2, 2),
    (1, 0),
    (2, 4),
)


class RoundResultsCarouselFixtureMixin(RoundIn60FixtureMixin):
    def setUp(self):
        super().setUp()
        self.temporary = tempfile.TemporaryDirectory(prefix="round-results-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.asset_root = self.root / "assets"
        self.asset_root.mkdir()
        self.register_crests(
            self.asset_root,
            [team.pk for team in self.teams],
        )

    def carousel_item(self, *, scorelines=TEN_RESULTS, postponed=False):
        self.create_round(scorelines=scorelines, postponed=postponed)
        generated = self.generated_from_existing_round()
        return generated.content_item

    def generated_from_existing_round(self):
        from content_engine.generation import generate_round_in_60_content

        return generate_round_in_60_content(self.select())

    def render(self, item, **kwargs):
        return render_carousel(
            item,
            artifact_root=self.root,
            asset_root=self.asset_root,
            **kwargs,
        )

    def layouts(self, item):
        content = validate_round_results_carousel(item)
        image = Image.new("RGB", (1080, 1350))
        draw = ImageDraw.Draw(image)
        layouts = [
            build_round_cover_layout(
                content,
                get_round_results_profile(CarouselSlideRole.COVER),
                draw,
            ),
            build_round_summary_layout(
                content,
                1,
                get_round_results_profile(CarouselSlideRole.SUMMARY),
                draw,
            ),
        ]
        pages = paginate_results(content.matches)
        for page, results in enumerate(pages, start=1):
            layouts.append(
                build_result_board_layout(
                    content,
                    results,
                    page + 1,
                    page,
                    len(pages),
                    get_round_results_profile(CarouselSlideRole.RESULT_BOARD),
                    draw,
                )
            )
        layouts.append(
            build_highlights_layout(
                content,
                len(layouts),
                get_round_results_profile(CarouselSlideRole.HIGHLIGHTS),
                draw,
            )
        )
        return tuple(layouts)


class RoundResultsRegistryAndPaginationTests(TestCase):
    def test_registry_contains_exact_two_supported_carousel_formats(self):
        self.assertEqual(
            registered_carousel_formats(),
            ("weekend_radar", "round_in_60"),
        )

    def test_unsupported_third_content_format_fails_closed(self):
        item = ContentItem.objects.create(
            content_key="unsupported-carousel",
            content_type=ContentItem.ContentType.MATCH_PREVIEW,
            status=ContentItem.Status.READY,
        )
        with self.assertRaisesRegex(CarouselRenderError, "do not support"):
            render_carousel(item)
        self.assertFalse(CarouselRender.objects.exists())

    def test_pagination_boundaries_preserve_order_without_empty_pages(self):
        self.assertEqual(MAX_RESULT_ROWS_PER_SLIDE, 5)
        for count, sizes in ((5, [5]), (6, [5, 1]), (10, [5, 5])):
            values = tuple(range(count))
            pages = paginate_results(values)
            with self.subTest(count=count):
                self.assertEqual([len(page) for page in pages], sizes)
                self.assertEqual(tuple(value for page in pages for value in page), values)
                self.assertTrue(all(pages))

    def test_pagination_rejects_empty_or_ungoverned_capacity(self):
        with self.assertRaises(ValueError):
            paginate_results(())
        for capacity in (0, 6, True):
            with self.subTest(capacity=capacity), self.assertRaises(ValueError):
                paginate_results((1,), capacity)


class RoundResultsStructureTests(RoundResultsCarouselFixtureMixin, TestCase):
    def test_ten_results_render_six_ordered_slides_with_every_result_once(self):
        item = self.carousel_item()
        expected_ids = tuple(
            entry["match_id"]
            for entry in item.structured_payload["round_in_60"]["result_matches"]
        )

        result = self.render(item)

        self.assertEqual(
            [slide.role for slide in result.slides],
            [
                CarouselSlideRole.COVER,
                CarouselSlideRole.SUMMARY,
                CarouselSlideRole.RESULT_BOARD,
                CarouselSlideRole.RESULT_BOARD,
                CarouselSlideRole.HIGHLIGHTS,
                CarouselSlideRole.CTA,
            ],
        )
        board_ids = tuple(
            match_id
            for slide in result.slides
            if slide.role == CarouselSlideRole.RESULT_BOARD
            for match_id in slide.match_ids
        )
        self.assertEqual(board_ids, expected_ids)
        self.assertEqual(len(board_ids), len(set(board_ids)))
        self.assertEqual(result.slides[0].match_ids, ())
        self.assertEqual(result.slides[1].match_ids, ())
        self.assertEqual(result.slides[-1].match_ids, ())

    def test_summary_and_highlights_use_exact_persisted_facts(self):
        item = self.carousel_item()
        data = item.structured_payload["round_in_60"]
        cover, summary, *_boards, highlights = self.layouts(item)

        self.assertEqual(cover.text("goals"), f"{data['total_goals']}\nGOALS")
        self.assertEqual(cover.text("results"), f"{data['result_match_count']}\nRESULTS")
        self.assertEqual(summary.text("total_value"), str(data["total_goals"]))
        self.assertEqual(summary.text("home_value"), str(data["home_wins"]))
        self.assertEqual(summary.text("away_value"), str(data["away_wins"]))
        self.assertEqual(summary.text("draw_value"), str(data["draws"]))
        self.assertEqual(summary.text("clean_value"), str(data["clean_sheet_wins"]))
        self.assertEqual(highlights.text("label_0"), "BIGGEST WINNING MARGIN")
        self.assertEqual(highlights.text("label_1"), "HIGHEST-SCORING MATCH")
        self.assertEqual(
            highlights.match_ids,
            tuple(
                dict.fromkeys(
                    (
                        data["biggest_winning_margin"]["match_id"],
                        data["highest_scoring_match"]["match_id"],
                    )
                )
            ),
        )

    def test_postponed_member_is_counted_but_never_becomes_score_row(self):
        item = self.carousel_item(scorelines=TEN_RESULTS[:9], postponed=True)
        content = validate_round_results_carousel(item)
        layouts = self.layouts(item)
        cover, summary = layouts[:2]

        self.assertEqual(content.facts.result_match_count, 9)
        self.assertEqual(content.facts.postponed_count, 1)
        self.assertEqual(cover.text("status"), "1 POSTPONED")
        self.assertEqual(summary.text("status"), "1 POSTPONED")
        board_ids = tuple(
            match_id
            for layout in layouts
            if layout.role == CarouselSlideRole.RESULT_BOARD
            for match_id in layout.match_ids
        )
        self.assertEqual(len(board_ids), 9)
        self.assertNotIn(self.teams[18].home_matches.last().pk, board_ids)

    def test_profiles_and_long_text_large_scores_remain_in_safe_geometry(self):
        self.tournament.name = "International Premier Football Championship"
        self.tournament.save()
        self.teams[0].name = "Borussia Mönchengladbach"
        self.teams[0].save()
        self.teams[1].name = "Wolverhampton Wanderers"
        self.teams[1].save()
        item = self.carousel_item(scorelines=((10, 0),) + TEN_RESULTS[1:])

        for layout in self.layouts(item):
            safe = layout.profile.spec.safe_bounds
            for key, bounds in layout.bounds():
                with self.subTest(position=layout.position, key=key):
                    self.assertGreaterEqual(bounds.left, safe.left)
                    self.assertGreaterEqual(bounds.top, safe.top)
                    self.assertLessEqual(bounds.right, safe.right)
                    self.assertLessEqual(bounds.bottom, safe.bottom)
            self.assertTrue(all(element.fit.font_size >= 17 for element in layout.text_elements))

        self.assertEqual(
            tuple(profile.key for profile in ROUND_RESULTS_PRESENTATION_PROFILES.values()),
            (
                "round_results_cover.v1",
                "round_results_summary.v1",
                "round_results_board.v1",
                "round_results_highlights.v1",
                "round_results_cta.v1",
            ),
        )


class RoundResultsProvenanceAndOutputTests(
    RoundResultsCarouselFixtureMixin, TestCase
):
    def test_manifest_and_normalized_slide_provenance_are_exact(self):
        item = self.carousel_item()
        result = self.render(item)
        source_ids = tuple(row.match_id for row in ordered_match_provenance(item))
        manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(manifest["version"], MANIFEST_VERSION)
        self.assertEqual(manifest["carousel_format"], "round_in_60")
        self.assertEqual(manifest["renderer_name"], RENDERER_NAME)
        self.assertEqual(manifest["renderer_version"], RENDERER_VERSION)
        board_ids = tuple(
            match_id
            for entry in manifest["slides"]
            if entry["role"] == "result_board"
            for match_id in entry["match_ids"]
        )
        self.assertEqual(board_ids, source_ids)
        for slide in result.slides:
            rows = CarouselSlideMatchProvenance.objects.filter(
                slide_id=slide.carousel_slide_render_id
            ).order_by("position", "id")
            self.assertEqual(tuple(row.match_id for row in rows), slide.match_ids)
        expected_highlights = tuple(
            dict.fromkeys(
                result.match_id
                for _label, result in governed_highlights(
                    validate_round_results_carousel(item).facts
                )
            )
        )
        self.assertEqual(result.slides[-2].match_ids, expected_highlights)

    def test_payload_provenance_mismatch_fails_without_artifacts_or_rows(self):
        item = self.carousel_item()
        changed = deepcopy(item.structured_payload)
        changed["round_in_60"]["result_matches"][2]["match_id"] += 999
        item.structured_payload = changed
        item.save()
        directory = "artifacts/content/graphics/demo/round-mismatch"

        with self.assertRaisesRegex(CarouselRenderError, "provenance"):
            self.render(item, artifact_directory=directory)

        self.assertFalse(CarouselRender.objects.exists())
        self.assertFalse(CarouselSlideRender.objects.exists())
        self.assertFalse(CarouselSlideMatchProvenance.objects.exists())
        self.assertFalse((self.root / directory / "manifest.json").exists())

    def test_render_uses_no_provider_network_or_round_fact_query(self):
        item = self.carousel_item()
        with patch.object(socket, "socket", side_effect=AssertionError("network access")):
            with CaptureQueriesContext(connection) as queries:
                self.render(item)
        sql = " ".join(query["sql"].lower() for query in queries.captured_queries)
        self.assertNotIn("data_collector", sql)
        self.assertNotIn("predictionpublication", sql)
        self.assertNotIn("matchstatistics", sql)

    def test_repeat_render_reuses_identical_png_manifest_key_and_metadata(self):
        item = self.carousel_item()
        first = self.render(item)
        slide_bytes = tuple(slide.path.read_bytes() for slide in first.slides)
        manifest_bytes = first.manifest_path.read_bytes()

        second = self.render(item)

        self.assertEqual(first, second)
        self.assertEqual(slide_bytes, tuple(slide.path.read_bytes() for slide in second.slides))
        self.assertEqual(manifest_bytes, second.manifest_path.read_bytes())
        self.assertEqual(CarouselRender.objects.count(), 1)
        self.assertEqual(CarouselSlideRender.objects.count(), 6)
        self.assertEqual(
            first.manifest_sha256,
            hashlib.sha256(manifest_bytes).hexdigest(),
        )


class RoundResultsAtomicFailureTests(RoundResultsCarouselFixtureMixin, TestCase):
    def test_one_missing_crest_fails_whole_carousel(self):
        item = self.carousel_item()
        self.teams[-1].content_crest_asset.delete()
        directory = "artifacts/content/graphics/demo/round-missing-crest"

        with self.assertRaisesRegex(CarouselRenderError, "MissingTeamCrest"):
            self.render(item, artifact_directory=directory)

        self.assertFalse(CarouselRender.objects.exists())
        self.assertFalse(CarouselSlideRender.objects.exists())
        self.assertFalse(CarouselSlideMatchProvenance.objects.exists())
        self.assertFalse((self.root / directory / "manifest.json").exists())

    def test_middle_result_board_failure_leaves_no_rows_or_files(self):
        item = self.carousel_item()
        original = compose_round_results_board

        def fail_second(content, results, position, page_number, page_count, profile, crest_map):
            if page_number == 2:
                raise RuntimeError("synthetic middle-board failure")
            return original(
                content, results, position, page_number, page_count, profile, crest_map
            )

        directory = "artifacts/content/graphics/demo/round-middle-failure"
        with patch(
            "content_engine.graphics.carousel.renderer.compose_round_results_board",
            side_effect=fail_second,
        ), self.assertRaisesRegex(CarouselRenderError, "middle-board"):
            self.render(item, artifact_directory=directory)

        self.assertFalse(CarouselRender.objects.exists())
        self.assertFalse(CarouselSlideRender.objects.exists())
        self.assertFalse(CarouselSlideMatchProvenance.objects.exists())
        self.assertFalse((self.root / directory).exists())
