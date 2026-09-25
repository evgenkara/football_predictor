"""Generate the local-only synthetic GC-004 visual-review carousel."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test.runner import DiscoverRunner
from PIL import Image, ImageDraw

from content_engine.assets.service import register_team_crest
from content_engine.generation import generate_weekend_radar_content
from content_engine.graphics.carousel import render_carousel
from content_engine.opportunities.weekend_radar import select_weekend_radar
from football.models import Match, Season, Team, Tournament
from predictions.services.snapshots import (
    MARKETS_SCHEMA_V1,
    create_prediction_snapshot,
    publish_prediction_snapshot,
)


NOW = datetime(2026, 9, 3, 6, 0, tzinfo=timezone.utc)
DEMO_DIRECTORY = "artifacts/content/graphics/demo/gc004-weekend-radar"


class Command(BaseCommand):
    help = "Generate the synthetic five-match GC-004 carousel using ephemeral test data."

    def handle(self, *args, **options):
        if not getattr(settings, "TEST_ONLY", False):
            raise CommandError("GC-004 demo generation requires config.settings_test.")

        runner = DiscoverRunner(verbosity=0, interactive=False)
        old_config = runner.setup_databases()
        try:
            result = self._generate()
        finally:
            runner.teardown_databases(old_config)

        report = {
            "manifest": {
                "path": result.manifest_artifact_path,
                "sha256": result.manifest_sha256,
                "size": result.manifest_file_size_bytes,
            },
            "slides": [
                {
                    "path": slide.artifact_path,
                    "sha256": slide.sha256,
                    "size": slide.file_size_bytes,
                }
                for slide in result.slides
            ],
        }
        self.stdout.write(json.dumps(report, indent=2, sort_keys=True))

    def _generate(self):
        names = (
            "Northbridge Athletic",
            "Riverside United",
            "Borussia Mönchengladbach",
            "Wolverhampton Wanderers",
            "Paris Saint-Germain",
            "Harbour City",
            "Forest Eleven",
            "Orange Borough",
            "Ivory Rovers",
            "Chartreuse FC",
        )
        competitions = (
            "Northern Premier Division",
            "Continental Championship League",
            "Capital Football League",
            "National Weekend Series",
            "Metropolitan First Division",
        )
        colors = (
            (35, 145, 110, 255),
            (236, 112, 38, 255),
            (84, 109, 214, 255),
            (163, 67, 167, 255),
            (34, 132, 197, 255),
            (208, 74, 67, 255),
            (43, 156, 79, 255),
            (234, 146, 32, 255),
            (91, 101, 120, 255),
            (140, 188, 42, 255),
        )
        with tempfile.TemporaryDirectory(prefix="gc004-demo-assets-") as temporary:
            temporary_root = Path(temporary)
            asset_root = temporary_root / "assets"
            teams = []
            for index, (name, color) in enumerate(zip(names, colors), start=1):
                team = Team.objects.create(name=name)
                source = temporary_root / f"crest-{index}.png"
                image = Image.new("RGBA", (320, 320), (0, 0, 0, 0))
                draw = ImageDraw.Draw(image)
                draw.rounded_rectangle(
                    (42, 24, 278, 296),
                    radius=72,
                    fill=color,
                    outline=(248, 247, 237, 255),
                    width=12,
                )
                draw.ellipse(
                    (96, 82, 224, 210),
                    outline=(248, 247, 237, 255),
                    width=10,
                )
                draw.text(
                    (160, 244),
                    f"{index:02d}",
                    anchor="mm",
                    fill=(248, 247, 237, 255),
                )
                image.save(source, format="PNG", optimize=False, compress_level=9)
                register_team_crest(
                    team=team,
                    source_path=source,
                    source_name="gc004-synthetic",
                    source_reference=f"synthetic demo crest {index}",
                    usage_approved=True,
                    asset_root=asset_root,
                )
                teams.append(team)

            matches = []
            probabilities = (0.61, 0.63, 0.65, 0.67, 0.69)
            for index, (competition, probability) in enumerate(
                zip(competitions, probabilities)
            ):
                tournament = Tournament.objects.create(
                    name=competition,
                    country_code="GB",
                )
                season = Season.objects.create(
                    tournament=tournament,
                    name="2026/27",
                )
                kickoff = datetime(
                    2026,
                    9,
                    4 + index // 2,
                    12 + index * 2,
                    30 if index % 2 else 0,
                    tzinfo=timezone.utc,
                )
                match = Match.objects.create(
                    home_team=teams[index * 2],
                    away_team=teams[index * 2 + 1],
                    tournament=tournament,
                    season=season,
                    start_timestamp=kickoff,
                    status="scheduled",
                )
                snapshot = create_prediction_snapshot(
                    match=match,
                    model_run_key=f"gc004-demo:{index + 1}",
                    model_name="gc004_synthetic",
                    model_version="1",
                    feature_version="gc004.demo.v1",
                    generated_at=kickoff - timedelta(hours=3),
                    data_cutoff_at=kickoff - timedelta(hours=4),
                    code_revision="gc004-demo",
                    markets_schema_version=MARKETS_SCHEMA_V1,
                    markets={
                        "match_result": {
                            "home": 0.36,
                            "draw": 0.31,
                            "away": 0.33,
                        },
                        "both_teams_to_score": {
                            "yes": probability,
                            "no": 1 - probability,
                        },
                        "total_goals": {
                            "2.5": {
                                "over": probability - 0.02,
                                "under": 1 - (probability - 0.02),
                            }
                        },
                    },
                    created_at=kickoff - timedelta(hours=2),
                )
                publish_prediction_snapshot(snapshot)
                matches.append(match)

            selection = select_weekend_radar(
                now=NOW,
                match_queryset=Match.objects.filter(pk__in=[match.pk for match in matches]),
                asset_root=asset_root,
            )
            generated = generate_weekend_radar_content(
                selection,
                now=NOW,
                asset_root=asset_root,
            )
            result = render_carousel(
                generated.content_item,
                artifact_root=settings.BASE_DIR,
                asset_root=asset_root,
                artifact_directory=DEMO_DIRECTORY,
            )
            self._contact_sheet(result)
            return result

    def _contact_sheet(self, result):
        width = 270
        height = 338
        sheet = Image.new("RGB", (width * 4, height * 2), (7, 31, 30))
        for index, slide in enumerate(result.slides):
            with Image.open(slide.path) as image:
                thumbnail = image.convert("RGB").resize(
                    (width, height), Image.Resampling.LANCZOS
                )
            sheet.paste(thumbnail, ((index % 4) * width, (index // 4) * height))
        path = (
            Path(settings.BASE_DIR)
            / "artifacts/content/graphics/demo/gc004-weekend-radar-contact-sheet.png"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(path, format="PNG", optimize=False, compress_level=9)
