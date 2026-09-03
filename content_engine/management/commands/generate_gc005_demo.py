"""Generate the local-only synthetic GC-005 visual-review carousel."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test import override_settings
from django.test.runner import DiscoverRunner
from PIL import Image, ImageDraw

from content_engine.assets.service import register_team_crest
from content_engine.generation import generate_round_in_60_content
from content_engine.graphics.carousel import render_carousel
from content_engine.opportunities import select_round_in_60
from football.models import Match, Season, Team, Tournament


KICKOFF = datetime(2026, 8, 22, 12, 30, tzinfo=timezone.utc)
DEMO_DIRECTORY = "artifacts/content/graphics/demo/gc005-round-results"
SCORELINES = (
    (5, 0),
    (2, 2),
    (1, 3),
    (2, 0),
    (1, 1),
    (0, 1),
    (3, 2),
    (0, 0),
    (4, 3),
    (2, 1),
)


class Command(BaseCommand):
    help = "Generate the synthetic ten-result GC-005 carousel using ephemeral test data."

    def handle(self, *args, **options):
        if not getattr(settings, "TEST_ONLY", False):
            raise CommandError("GC-005 demo generation requires config.settings_test.")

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
                    "role": slide.role.value,
                    "sha256": slide.sha256,
                    "size": slide.file_size_bytes,
                }
                for slide in result.slides
            ],
        }
        self.stdout.write(json.dumps(report, indent=2, sort_keys=True))

    def _generate(self):
        names = (
            "Northbridge Athletic", "Riverside United",
            "Borussia Mönchengladbach", "Wolverhampton Wanderers",
            "Harbour City", "Kingsway Rovers",
            "Eastgate Albion", "Westfield Town",
            "Metropolitan FC", "Union Sporting",
            "Oakwood Eleven", "Redbridge County",
            "Capital Athletic", "Coastal United",
            "Green Park", "Amber Borough",
            "Victoria City", "Foundry Rovers",
            "Orchard FC", "Summit Wanderers",
        )
        colors = (
            (43, 207, 119, 255), (247, 184, 57, 255),
            (68, 110, 214, 255), (221, 67, 67, 255),
            (40, 151, 190, 255), (156, 77, 190, 255),
            (45, 166, 95, 255), (225, 113, 42, 255),
            (89, 102, 121, 255), (198, 164, 40, 255),
            (37, 130, 89, 255), (191, 66, 74, 255),
            (70, 97, 188, 255), (30, 146, 160, 255),
            (72, 166, 108, 255), (220, 145, 42, 255),
            (129, 83, 188, 255), (175, 72, 58, 255),
            (91, 151, 63, 255), (47, 120, 177, 255),
        )
        with tempfile.TemporaryDirectory(prefix="gc005-demo-assets-") as temporary:
            temporary_root = Path(temporary)
            asset_root = temporary_root / "assets"
            asset_root.mkdir()
            teams = []
            for index, (name, color) in enumerate(zip(names, colors), start=1):
                team = Team.objects.create(name=name)
                source = temporary_root / f"crest-{index}.png"
                image = Image.new("RGBA", (320, 320), (0, 0, 0, 0))
                draw = ImageDraw.Draw(image)
                draw.polygon(
                    ((160, 20), (282, 74), (260, 244), (160, 302), (60, 244), (38, 74)),
                    fill=color,
                    outline=(250, 253, 250, 255),
                )
                draw.ellipse(
                    (96, 82, 224, 210),
                    outline=(250, 253, 250, 255),
                    width=10,
                )
                draw.text(
                    (160, 246), f"{index:02d}", anchor="mm",
                    fill=(250, 253, 250, 255),
                )
                image.save(source, format="PNG", optimize=False, compress_level=9)
                register_team_crest(
                    team=team,
                    source_path=source,
                    source_name="gc005-synthetic",
                    source_reference=f"synthetic demo crest {index}",
                    usage_approved=True,
                    asset_root=asset_root,
                )
                teams.append(team)

            tournament = Tournament.objects.create(
                name="Premier Demo League",
                country_code="GB",
            )
            season = Season.objects.create(tournament=tournament, name="2026/27")
            for index, (home_score, away_score) in enumerate(SCORELINES):
                Match.objects.create(
                    home_team=teams[index * 2],
                    away_team=teams[index * 2 + 1],
                    tournament=tournament,
                    season=season,
                    start_timestamp=KICKOFF + timedelta(hours=index),
                    status="finished",
                    home_score=home_score,
                    away_score=away_score,
                    round_number=7,
                )

            with override_settings(
                ROUND_IN_60_TOURNAMENT_ALLOWLIST=(tournament.pk,)
            ):
                selection = select_round_in_60(
                    tournament=tournament,
                    season=season,
                    round_number=7,
                )
                generated = generate_round_in_60_content(selection)
            result = render_carousel(
                generated.content_item,
                artifact_root=settings.BASE_DIR,
                asset_root=asset_root,
                artifact_directory=DEMO_DIRECTORY,
            )
            self._contact_sheet(result)
            return result

    def _contact_sheet(self, result):
        width, height = 360, 450
        sheet = Image.new("RGB", (width * 3, height * 2), (7, 11, 13))
        for index, slide in enumerate(result.slides):
            with Image.open(slide.path) as image:
                thumbnail = image.convert("RGB").resize(
                    (width, height), Image.Resampling.LANCZOS
                )
            sheet.paste(thumbnail, ((index % 3) * width, (index // 3) * height))
        path = (
            Path(settings.BASE_DIR)
            / "artifacts/content/graphics/demo/gc005-round-results-contact-sheet.png"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(path, format="PNG", optimize=False, compress_level=9)
