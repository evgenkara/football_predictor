"""Up to 9 Russian football video previews/day on three platforms, no publishing."""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from football.editorial_stories import plan_native_videos
from football.editorial_video import EditorialMediaError, render_story


class Command(BaseCommand):
    help = "Preview or explicitly render local Russian vertical football MP4s; never publish."

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=int, default=72)
        parser.add_argument("--limit", type=int, default=9)
        parser.add_argument("--match-id", type=int, default=None)
        parser.add_argument("--render", action="store_true")
        parser.add_argument("--confirm-local-render", action="store_true")

    def handle(self, *args, **opts):
        if not 1 <= opts["hours"] <= 168 or not 1 <= opts["limit"] <= 9:
            raise CommandError("--hours must be 1..168; --limit must be 1..9.")
        if opts["match_id"] is not None and opts["match_id"] < 1:
            raise CommandError("--match-id must be positive.")
        if opts["confirm_local_render"] and not opts["render"]:
            raise CommandError("--confirm-local-render requires --render.")
        if opts["render"] and not opts["confirm_local_render"]:
            raise CommandError("Explicit --confirm-local-render is required.")
        root = Path(settings.BASE_DIR).resolve()
        if opts["render"] and root.is_relative_to(Path("/opt/magicscore")):
            raise CommandError("Rendering is forbidden in the VPS web release.")

        try:
            stories = plan_native_videos(
                hours=opts["hours"], limit=opts["limit"], match_id=opts["match_id"]
            )
        except Exception as exc:
            raise CommandError("Read-only editorial selection failed.") from exc

        report = []
        failures = 0
        for story in stories:
            row = {
                "platform": story.platform,
                "slot": story.slot,
                "topic": story.topic,
                "match_id": story.match_id,
                "tournament": story.tournament,
                "fixture": f"{story.home_team} — {story.away_team}",
            }
            if opts["render"]:
                try:
                    row.update(render_story(story, output_root=root))
                except (EditorialMediaError, OSError, ValueError) as exc:
                    failures += 1
                    row["outcome"] = "render_failed"
                    row["error_class"] = type(exc).__name__
                    row["error"] = str(exc)[:240]
                else:
                    row["outcome"] = "mp4_ready_for_human_review"
            else:
                row["outcome"] = "read_only_candidate"
                row["script"] = [scene.speech for scene in story.scenes]
            report.append(row)
        self.stdout.write(json.dumps({
            "mode": "local_render" if opts["render"] else "read_only",
            "max_daily_videos": 9,
            "candidates": len(stories),
            "render_failures": failures,
            "provider_http": 0,
            "database_writes": 0,
            "publication_requests": 0,
            "results": report,
        }, ensure_ascii=False, indent=2))
        if opts["render"] and failures and failures == len(stories):
            raise CommandError("No MP4 passed the local render gate.")
