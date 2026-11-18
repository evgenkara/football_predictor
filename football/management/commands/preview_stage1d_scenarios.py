"""Read-only Magicscore Stage 1D scenario preview; no rendering or publishing."""

import hashlib
import json
import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from football.stage1d_selection import shortlist_stage1d_stories


class Command(BaseCommand):
    help = "Preview approved Stage 1D scripts; optionally export verified JSON manifests."

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=int, default=72)
        parser.add_argument("--limit-per-type", type=int, default=1)
        parser.add_argument("--match-id", type=int)
        parser.add_argument(
            "--export", action="store_true",
            help="Explicitly write local JSON storyboards (never render or publish).",
        )

    def handle(self, *args, **options):
        try:
            stories = shortlist_stage1d_stories(
                hours=options["hours"],
                limit_per_type=options["limit_per_type"],
                only_match_id=options["match_id"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        except Exception as exc:
            raise CommandError(
                f"Local-only source selection failed ({type(exc).__name__}); "
                "no external requests or writes were attempted."
            ) from exc

        results = []
        for story in stories:
            manifest = story.manifest()
            entry = {
                "format": story.content_type,
                "match_id": story.fixture.match_id,
                "teams": f"{story.fixture.home_team} — {story.fixture.away_team}",
                "duration_seconds": manifest["duration_seconds"],
                "scenes": manifest["scenes"],
                "provenance": manifest["provenance"],
            }
            if options["export"]:
                base = (
                    Path(settings.BASE_DIR) / "artifacts/content/stage1d/storyboards"
                ).resolve()
                if not base.is_relative_to(Path(settings.BASE_DIR).resolve()):
                    raise CommandError("Storyboard output root escapes the project.")
                content = (
                    json.dumps(manifest, sort_keys=True, ensure_ascii=False, indent=2)
                    + "\n"
                ).encode("utf-8")
                digest = hashlib.sha256(content).hexdigest()
                target = base / (
                    f"{story.content_type}-m{story.fixture.match_id}-{digest[:16]}.json"
                )
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    if target.read_bytes() != content:
                        raise CommandError("A conflicting storyboard file exists.")
                else:
                    # Exclusive create: do not overwrite an existing storyboard.
                    try:
                        with target.open("xb") as handle:
                            handle.write(content)
                    except FileExistsError as exc:
                        raise CommandError("Concurrent storyboard creation detected.") from exc
                entry["manifest_path"] = str(target.relative_to(settings.BASE_DIR))
                entry["manifest_sha256"] = digest
            results.append(entry)

        self.stdout.write(json.dumps({
            "visual_template": "magicscore-stage1d-living-hold",
            "visual_changes": 0,
            "source_data": "existing_local_postgresql",
            "mode": "export_storyboards" if options["export"] else "read_only",
            "count": len(results),
            "provider_http": 0,
            "database_writes": 0,
            "social_publication_requests": 0,
            "video_rendered": 0,
            "results": results,
        }, ensure_ascii=False, indent=2))
