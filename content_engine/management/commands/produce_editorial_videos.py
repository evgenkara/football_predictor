"""Bounded, offline, explicitly confirmed production of Russian video previews."""

from __future__ import annotations

import json
import shutil
from collections import defaultdict
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from content_engine.assets.resolver import MissingTeamCrest, resolve_team_crests
from content_engine.audio.models import VoiceConfig
from content_engine.audio.renderer import (
    RENDERER_VERSION as AUDIO_VERSION,
    AudioRenderError,
    render_audiovisual_video,
)
from content_engine.audio.tts import EspeakNgBackend, TtsError
from content_engine.generation import generate_content_from_opportunity
from content_engine.generation.models import ContentGenerationError
from content_engine.models import ContentRender, ContentItem
from content_engine.opportunities.models import OpportunityContentType
from content_engine.rendering.presentation import RenderPresentationContext
from content_engine.rendering.renderer import (
    RENDERER_VERSION as VISUAL_VERSION,
    RenderError,
    render_vertical_video,
)
from content_engine.services.editorial_selection import select_editorial_opportunities
from football.models import Match


VOICE = VoiceConfig(
    backend="espeak-ng",
    voice="ru",
    speaking_rate=165,
    maximum_speaking_rate=185,
    language="ru",
)
TYPES = (
    OpportunityContentType.POST_MATCH_REVIEW,
    OpportunityContentType.PREDICTION_OF_DAY,
    OpportunityContentType.STAT_BATTLE,
    OpportunityContentType.MATCH_PREVIEW,
)
MAX_RENDER_ATTEMPTS = 3


def choose_distinct_opportunities(opportunities, limit):
    """One match per output; round-robin topics for varied daily editorial inventory."""
    groups = defaultdict(list)
    for opportunity in opportunities:
        if opportunity.content_type in TYPES:
            groups[opportunity.content_type].append(opportunity)
    chosen, seen = [], set()
    for rank in range(max((len(v) for v in groups.values()), default=0)):
        for kind in TYPES:
            group = groups[kind]
            if rank >= len(group):
                continue
            opportunity = group[rank]
            if opportunity.match_id not in seen:
                seen.add(opportunity.match_id)
                chosen.append(opportunity)
                if len(chosen) == limit:
                    return tuple(chosen)
    return tuple(chosen)


def _existing_success(content_item, version):
    return ContentRender.objects.filter(
        content_item=content_item,
        status=ContentRender.Status.SUCCEEDED,
        renderer_name="magicscore_vertical",
        renderer_version=version,
    ).order_by("-created_at", "-pk").first()


def _next_attempt_key(content_item, kind):
    prefix = f"editorial-ru:{kind}:{content_item.pk}:"
    used = set(
        ContentRender.objects.filter(render_key__startswith=prefix)
        .values_list("render_key", flat=True)
    )
    for attempt in range(1, MAX_RENDER_ATTEMPTS + 1):
        key = f"{prefix}attempt-{attempt}"
        if key not in used:
            return key
    raise ValueError("Render retry ceiling reached for this content item.")


def produce_one(opportunity, *, now, prototype_music):
    generated = generate_content_from_opportunity(opportunity, now=now, language="ru")
    item = generated.content_item
    presentation = RenderPresentationContext(timezone="Europe/Kyiv")
    final = _existing_success(item, AUDIO_VERSION)
    if final is not None:
        return item, final
    silent = _existing_success(item, VISUAL_VERSION)
    if silent is None:
        if item.status != ContentItem.Status.READY:
            raise ValueError("Existing Russian content cannot start another visual render.")
        silent = render_vertical_video(
            item,
            render_key=_next_attempt_key(item, "visual"),
            presentation_context=presentation,
        )
    if item.status != ContentItem.Status.RENDERED:
        item.refresh_from_db()
    final = render_audiovisual_video(
        item,
        source_render=silent,
        render_key=_next_attempt_key(item, "audio"),
        voice_config=VOICE,
        presentation_context=presentation,
        allow_prototype_music=prototype_music,
    )
    return item, final


class Command(BaseCommand):
    help = "Preview approved stories; optionally render Russian MP4 locally, never publish."

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=int, default=48)
        parser.add_argument("--limit", type=int, default=1)
        parser.add_argument("--match-id", type=int, default=None)
        parser.add_argument("--render", action="store_true")
        parser.add_argument("--confirm-local-render", action="store_true")
        parser.add_argument("--diagnostic-music", action="store_true")

    def handle(self, *args, **options):
        limit, hours = options["limit"], options["hours"]
        if not (1 <= limit <= 9 and 1 <= hours <= 168):
            raise CommandError("--limit must be 1..9; --hours must be 1..168.")
        if options["confirm_local_render"] and not options["render"]:
            raise CommandError("--confirm-local-render requires --render.")
        if options["diagnostic_music"] and not options["render"]:
            raise CommandError("--diagnostic-music requires --render.")
        if options["render"] and not options["confirm_local_render"]:
            raise CommandError("Local rendering requires --confirm-local-render.")
        match_id = options["match_id"]
        if match_id is not None and match_id <= 0:
            raise CommandError("--match-id must be positive.")

        now = timezone.now()
        try:
            selected = select_editorial_opportunities(
                start_at=now - timedelta(hours=36),
                end_at=now + timedelta(hours=hours),
                now=now,
                content_types=TYPES,
                limit=max(20, limit * 4),
            )
        except Exception as exc:
            raise CommandError("Editorial selection failed; no provider requests sent.") from exc

        if match_id is not None:
            selected = tuple(o for o in selected if o.match_id == match_id)
        chosen = choose_distinct_opportunities(selected, limit)
        matches = {
            m.pk: m for m in Match.objects.filter(
                pk__in=[o.match_id for o in chosen]
            ).select_related("home_team", "away_team", "tournament")
        }
        items = []
        for opportunity in chosen:
            match = matches[opportunity.match_id]
            candidate = {
                "match_id": match.pk,
                "tournament_id": match.tournament_id,
                "tournament": match.tournament.name,
                "fixture": f"{match.home_team.name} — {match.away_team.name}",
                "format": opportunity.content_type.value,
            }
            try:
                resolve_team_crests(
                    home_team_id=match.home_team_id,
                    away_team_id=match.away_team_id,
                )
            except MissingTeamCrest:
                candidate["outcome"] = "blocked_missing_approved_crest"
            else:
                candidate["outcome"] = "eligible"
            items.append((opportunity, candidate))

        if not options["render"]:
            self.stdout.write(json.dumps({
                "mode": "read_only",
                "provider_http": 0,
                "db_writes": 0,
                "video_cap": limit,
                "candidates": [row for _, row in items],
            }, ensure_ascii=False, indent=2))
            return

        if not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")):
            raise CommandError("FFmpeg/FFprobe are not installed.")
        try:
            EspeakNgBackend()  # Local, no download. Never treated as a production voice.
        except TtsError as exc:
            raise CommandError("Russian diagnostic eSpeak-ng is unavailable.") from exc

        report, successes = [], 0
        for opportunity, candidate in items:
            row = dict(candidate)
            if row["outcome"] != "eligible":
                report.append(row)
                continue
            try:
                item, final = produce_one(
                    opportunity, now=timezone.now(),
                    prototype_music=options["diagnostic_music"],
                )
            except (ContentGenerationError, RenderError, AudioRenderError, ValueError) as exc:
                row["outcome"] = "failed"
                row["error_type"] = type(exc).__name__
            else:
                row.update({
                    "outcome": "rendered_diagnostic_not_approved_for_publication",
                    "content_id": item.pk,
                    "render_id": final.pk,
                    "mp4": final.artifact_path,
                    "sha256": final.artifact_sha256,
                    "duration_ms": final.duration_ms,
                })
                successes += 1
            report.append(row)
        self.stdout.write(json.dumps({
            "mode": "local_diagnostic_render",
            "provider_http": 0,
            "publication_jobs_created": 0,
            "rendered": successes,
            "results": report,
        }, ensure_ascii=False, indent=2))
        if not successes:
            raise CommandError("No diagnostic MP4 rendered; see classified outcomes above.")
