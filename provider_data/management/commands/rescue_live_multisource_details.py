"""Recover missing LIVE stats and confirmed lineups from stored, verified providers.

No HTTP. No fixture ID guesses. No changes outside explicitly named
canonical matches. Preview is read-only; --apply writes only verified projections.
"""
from collections import Counter
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from football.models import Match
from provider_data.models import (
    ProviderMatchLink,
    ProviderRawSnapshot,
    ProviderMatchLineupObservation,
    ProviderMatchStatisticsObservation,
)
from provider_data.management.commands.normalize_bsd_football_details import (
    persist_snapshot as normalize_bsd_snapshot,
)
from provider_data.management.commands.normalize_goal_api_details import (
    Command as GoalNormalizer,
)
from provider_data.services.multisource_match_center import (
    project_multisource_details,
)
from provider_data.services.promiedos_statistics_bridge import (
    project_gamecenter_statistics,
)
from web.services.match_center import build_match_center, build_match_live_state


PROVIDERS = ("bsd_football", "goal_api", "promiedos")
CAPABILITIES = (
    ("team_match_stats", "statistics"),
    ("lineups", "lineups"),
)


def _parse_ids(value):
    parts = value.split(",")
    if (not parts or len(parts) > 100 or
            any(not p.isdecimal() or int(p) <= 0 for p in parts)):
        raise CommandError("--match-ids must contain 1..100 positive numeric IDs")
    result = sorted({int(p) for p in parts})
    if len(result) != len(parts):
        raise CommandError("--match-ids contains duplicates")
    return result


def _rendered_state(match):
    center = (
        build_match_live_state(match)
        if match.status == "live"
        else build_match_center(match)
    )
    return {
        "statistics": bool(center.get("has_statistics")),
        "home_xi": bool(center.get("has_home_lineup") or center.get("home_lineup")),
        "away_xi": bool(center.get("has_away_lineup") or center.get("away_lineup")),
    }


class Command(BaseCommand):
    help = "Rescue explicitly selected current/recent matches from verified stored BSD, GOAL and Promiedos observations; HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--match-ids", required=True)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        ids = _parse_ids(options["match_ids"])
        now = timezone.now()
        matches = {
            m.pk: m for m in Match.objects.filter(pk__in=ids).select_related(
                "home_team", "away_team", "tournament", "season",
            )
        }
        missing = sorted(set(ids) - set(matches))
        if missing:
            raise CommandError("Unknown canonical match IDs: " + ",".join(map(str, missing)))

        eligible = {
            pk: m for pk, m in matches.items()
            if m.status in ("live", "finished")
            and now - timedelta(hours=30) <= m.start_timestamp <= now
        }
        if not eligible:
            self.stdout.write(
                "TARGETED LIVE RESCUE: no current/recent live-or-finished targets; HTTP=0 WRITES=0"
            )
            return

        before = {pk: _rendered_state(m) for pk, m in eligible.items()}
        links = list(ProviderMatchLink.objects.filter(
            match_id__in=eligible,
            provider__slug__in=PROVIDERS[:2],
            provider__is_enabled=True,
            is_safe=True, is_verified=True,
            source_kickoff__isnull=False,
        ).select_related("provider", "match").order_by(
            "match_id", "provider__slug", "external_match_id",
        ))
        goal_normalizer = GoalNormalizer()
        counters = Counter()
        evidence = {pk: [] for pk in eligible}

        for link in links:
            match = eligible[link.match_id]
            if abs((link.source_kickoff - match.start_timestamp).total_seconds()) > 300:
                counters["kickoff_conflict"] += 1
                continue

            for cap, kind in CAPABILITIES:
                qs = ProviderRawSnapshot.objects.filter(
                    provider=link.provider,
                    external_match_id=link.external_match_id,
                    capability=cap,
                    semantic_status="success",
                    fetched_at__lte=now,
                    fetched_at__gte=now - timedelta(hours=48),
                )
                if match.status == "live":
                    qs = qs.filter(fetched_at__gte=now - timedelta(minutes=12))
                snap = qs.order_by("-fetched_at", "-pk").first()
                if snap is None:
                    counters["no_fresh_" + link.provider.slug + "_" + kind] += 1
                    continue
                evidence[match.pk].append(link.provider.slug + ":" + kind)
                model = (
                    ProviderMatchStatisticsObservation
                    if kind == "statistics"
                    else ProviderMatchLineupObservation
                )
                existing = model.objects.filter(snapshot=snap).first()
                if existing is not None:
                    if (existing.match_id != match.pk or
                            existing.provider_id != link.provider_id or
                            existing.external_match_id != link.external_match_id):
                        counters["typed_identity_conflict"] += 1
                        continue
                    counters["typed_cached"] += 1
                    continue

                if link.provider.slug == "bsd_football":
                    outcome = normalize_bsd_snapshot(
                        snap, link, dry_run=not options["apply"],
                    )
                    counters["bsd_" + outcome] += 1
                else:
                    if kind == "statistics":
                        goal_normalizer.normalize_stats(
                            link.provider, link, snap, counters,
                            dry_run=not options["apply"], force=False,
                        )
                    else:
                        goal_normalizer.normalize_lineup(
                            link.provider, link, snap, counters,
                            dry_run=not options["apply"], force=False,
                        )

        if options["apply"]:
            projects = project_multisource_details(
                now=timezone.now(), match_ids=set(eligible), limit=500, apply=True,
            )
            prom = project_gamecenter_statistics(
                now=timezone.now(), match_ids=set(eligible), limit=500,
            )
        else:
            projects = project_multisource_details(
                now=now, match_ids=set(eligible), limit=500, apply=False,
            )
            prom = (0, 0, 0)  # Promiedos projector is write-only; never run it in preview.

        after = {
            pk: _rendered_state(m) if options["apply"] else before[pk]
            for pk, m in eligible.items()
        }
        recovered = []
        self.stdout.write(
            "TARGETED LIVE RESCUE: mode=%s targets=%d eligible=%d HTTP=0"
            % ("APPLY" if options["apply"] else "PREVIEW", len(ids), len(eligible))
        )
        for pk in ids:
            m = matches[pk]
            if pk not in eligible:
                self.stdout.write(
                    "MATCH=%d %s - %s SKIPPED_WINDOW status=%s"
                    % (pk, m.home_team.name, m.away_team.name, m.status)
                )
                continue
            prev, post = before[pk], after[pk]
            delta = [name for name, ok in post.items() if ok and not prev[name]]
            if delta:
                recovered.append(pk)
            values = ",".join(
                "%s=%s->%s" % (kind, int(prev[kind]), int(post[kind]))
                for kind in ("statistics", "home_xi", "away_xi")
            )
            self.stdout.write(
                "MATCH=%d %s - %s %s VERIFIED_RAW=%s RECOVERED=%s"
                % (
                    pk, m.home_team.name, m.away_team.name, values,
                    ",".join(sorted(set(evidence[pk]))) or "none",
                    ",".join(delta) or "none",
                )
            )
        self.stdout.write("NORMALIZED=%s" % dict(sorted(counters.items())))
        self.stdout.write("PROJECTED=%s" % projects)
        self.stdout.write(
            "PROMIEDOS_STATS: eligible=%d updated=%d skipped=%d"
            % prom
        )
        self.stdout.write(
            "LIVE RESCUE RESULT: recovered_matches=%d IDs=%s HTTP=0"
            % (len(recovered), ",".join(map(str, recovered)))
        )
