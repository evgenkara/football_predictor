from __future__ import annotations

from difflib import SequenceMatcher
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.contrib.contenttypes.models import (
    ContentType,
)
from django.core.management.base import BaseCommand
from django.utils import timezone

from football.models import Match
from provider_data.adapters.jleague_official import (
    FetchResult,
    extract_flight,
    extract_match_identity,
    normalize_team_name,
)
from provider_data.raw_storage import load_snapshot_html

from provider_data.models import (
    Provider,
    ProviderEntityLink,
    ProviderEntityType,
    ProviderMatchLink,
    ProviderRawSnapshot,
    ResolutionDecision,
    ResolutionMethod,
)


TOURNAMENT_MAP = {
    "j1": 88,
    "j2": 96,
    "j3": 87,
    "leaguecup": 1018,
}


def ratio(a, b):
    a = normalize_team_name(a)
    b = normalize_team_name(b)

    if not a or not b:
        return 0.0

    if a == b:
        return 1.0

    if (
        a in b
        or b in a
    ):
        short = min(
            len(a),
            len(b),
        )
        long = max(
            len(a),
            len(b),
        )

        if short >= 5:
            return max(
                0.90,
                short / long,
            )

    return SequenceMatcher(
        None,
        a,
        b,
    ).ratio()


def build_result(snapshot):
    payload = snapshot.payload or {}

    html = load_snapshot_html(
        snapshot
    )

    flight = (
        payload.get("flight")
        or extract_flight(html)
    )

    parts = (
        snapshot.external_match_id
        or ""
    ).split(":")

    year = None
    route_id = ""

    if len(parts) >= 3:
        try:
            year = int(parts[1])
        except Exception:
            pass

        route_id = parts[2]

    return FetchResult(
        url=snapshot.endpoint,
        status=snapshot.http_status or 200,
        headers=(
            snapshot.response_headers
            or {}
        ),
        raw=html.encode(
            "utf-8"
        ),
        html=html,
        flight=flight,
        sha256=(
            snapshot.content_sha256
        ),
        external_match_id=(
            snapshot.external_match_id
        ),
        tournament_code=(
            snapshot.external_tournament_id
        ),
        season_year=year,
        route_id=route_id,
    )


class Command(BaseCommand):
    help = (
        "Resolve J.League official snapshots "
        "to canonical football.Match."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--snapshot-id",
            type=int,
        )

        parser.add_argument(
            "--apply",
            action="store_true",
        )

        parser.add_argument(
            "--min-score",
            type=float,
            default=0.86,
        )

        parser.add_argument(
            "--min-margin",
            type=float,
            default=0.08,
        )

        parser.add_argument(
            "--max-kickoff-minutes",
            type=int,
            default=180,
        )

    def handle(self, *args, **opts):
        provider = Provider.objects.get(
            slug="jleague_official"
        )

        qs = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                external_match_id__gt="",
            )
            .order_by("id")
        )

        if opts["snapshot_id"]:
            qs = qs.filter(
                id=opts["snapshot_id"]
            )

        seen = set()

        stats = {
            "snapshots": 0,
            "unique": 0,
            "parsed": 0,
            "accepted": 0,
            "ambiguous": 0,
            "no_candidate": 0,
            "parse_fail": 0,
        }

        for snapshot in qs.iterator(
            chunk_size=100
        ):
            external_id = (
                snapshot.external_match_id
            )

            if external_id in seen:
                continue

            seen.add(
                external_id
            )

            stats["unique"] += 1

            try:
                result = build_result(
                    snapshot
                )

                source = extract_match_identity(
                    result
                )
            except Exception as exc:
                stats["parse_fail"] += 1
                self.stdout.write(
                    f"PARSE_FAIL "
                    f"{external_id} "
                    f"{exc}"
                )
                continue

            home = (
                source["home_name"]
            )
            away = (
                source["away_name"]
            )
            kickoff = (
                source["kickoff"]
            )

            if (
                not home
                or not away
                or kickoff is None
            ):
                stats["parse_fail"] += 1

                self.stdout.write(
                    f"PARSE_EMPTY "
                    f"{external_id} "
                    f"home={home!r} "
                    f"away={away!r} "
                    f"kickoff={kickoff}"
                )
                continue

            stats["parsed"] += 1

            tid = TOURNAMENT_MAP.get(
                source[
                    "tournament_code"
                ]
            )

            if not tid:
                stats["no_candidate"] += 1

                self.stdout.write(
                    f"NO_TOURNAMENT "
                    f"{external_id} "
                    f"{source['tournament_code']}"
                )
                continue

            source_utc = kickoff.astimezone(
                ZoneInfo("UTC")
            )

            window = timedelta(
                minutes=opts[
                    "max_kickoff_minutes"
                ]
            )

            candidates = list(
                Match.objects
                .filter(
                    tournament_id=tid,
                    start_timestamp__gte=(
                        source_utc
                        - window
                    ),
                    start_timestamp__lte=(
                        source_utc
                        + window
                    ),
                )
                .select_related(
                    "home_team",
                    "away_team",
                )
            )

            ranked = []

            for match in candidates:
                direct_home = ratio(
                    home,
                    match.home_team.name,
                )

                direct_away = ratio(
                    away,
                    match.away_team.name,
                )

                reverse_home = ratio(
                    home,
                    match.away_team.name,
                )

                reverse_away = ratio(
                    away,
                    match.home_team.name,
                )

                direct_name = (
                    direct_home
                    + direct_away
                ) / 2.0

                reverse_name = (
                    reverse_home
                    + reverse_away
                ) / 2.0

                delta = abs(
                    (
                        match.start_timestamp
                        - source_utc
                    ).total_seconds()
                )

                max_delta = max(
                    1.0,
                    float(
                        opts[
                            "max_kickoff_minutes"
                        ]
                        * 60
                    ),
                )

                time_score = max(
                    0.0,
                    1.0 - (
                        delta
                        / max_delta
                    ),
                )

                direct = (
                    0.85 * direct_name
                    + 0.15 * time_score
                )

                reverse = (
                    0.85 * reverse_name
                    + 0.15 * time_score
                )

                ranked.append(
                    {
                        "match": match,
                        "direct": direct,
                        "reverse": reverse,
                        "name": direct_name,
                        "delta": int(delta),
                    }
                )

            ranked.sort(
                key=lambda x: (
                    x["direct"],
                    -x["delta"],
                ),
                reverse=True,
            )

            if not ranked:
                stats["no_candidate"] += 1

                self.stdout.write(
                    f"NO_CANDIDATE "
                    f"{external_id} "
                    f"{home} - {away} "
                    f"{source_utc}"
                )
                continue

            best = ranked[0]

            second_score = (
                ranked[1]["direct"]
                if len(ranked) > 1
                else 0.0
            )

            candidate_margin = (
                best["direct"]
                - second_score
            )

            reverse_margin = (
                best["direct"]
                - best["reverse"]
            )

            accepted = (
                best["direct"]
                >= opts["min_score"]
                and reverse_margin
                >= opts["min_margin"]
                and candidate_margin
                >= 0.03
            )

            label = (
                "ACCEPT"
                if accepted
                else "REVIEW"
            )

            self.stdout.write(
                f"{label:7} "
                f"{external_id:20} "
                f"match={best['match'].id:<8} "
                f"score={best['direct']:.4f} "
                f"reverse={best['reverse']:.4f} "
                f"cand_margin={candidate_margin:.4f} "
                f"delta={best['delta']:5}s | "
                f"{home} - {away} -> "
                f"{best['match'].home_team.name} - "
                f"{best['match'].away_team.name}"
            )

            if not accepted:
                stats["ambiguous"] += 1
                continue

            stats["accepted"] += 1

            if not opts["apply"]:
                continue

            now = timezone.now()

            ProviderMatchLink.objects.update_or_create(
                provider=provider,
                external_match_id=(
                    external_id
                ),
                defaults={
                    "match": (
                        best["match"]
                    ),
                    "external_home_team_id": "",
                    "external_away_team_id": "",
                    "external_tournament_id": (
                        source[
                            "tournament_code"
                        ]
                    ),
                    "external_home_name": home,
                    "external_away_name": away,
                    "source_kickoff": (
                        kickoff
                    ),
                    "source_home_score": (
                        source[
                            "home_score"
                        ]
                    ),
                    "source_away_score": (
                        source[
                            "away_score"
                        ]
                    ),
                    "resolution_method": (
                        ResolutionMethod.FUZZY
                    ),
                    "confidence": (
                        best["direct"]
                    ),
                    "direct_score": (
                        best["direct"]
                    ),
                    "reverse_score": (
                        best["reverse"]
                    ),
                    "margin": (
                        min(
                            reverse_margin,
                            candidate_margin,
                        )
                    ),
                    "kickoff_delta_seconds": (
                        best["delta"]
                    ),
                    "is_safe": True,
                    "is_verified": False,
                    "evidence": {
                        "source_snapshot_id": (
                            snapshot.id
                        ),
                        "name_score": (
                            best["name"]
                        ),
                        "candidate_margin": (
                            candidate_margin
                        ),
                        "reverse_margin": (
                            reverse_margin
                        ),
                        "resolver": (
                            "jleague_v1"
                        ),
                    },
                    "last_seen_at": now,
                },
            )

            ct = ContentType.objects.get_for_model(
                Match
            )

            ProviderEntityLink.objects.update_or_create(
                provider=provider,
                entity_type=(
                    ProviderEntityType.MATCH
                ),
                external_id=external_id,
                defaults={
                    "external_name": (
                        f"{home} - {away}"
                    ),
                    "parent_external_id": (
                        source[
                            "tournament_code"
                        ]
                    ),
                    "canonical_content_type": ct,
                    "canonical_object_id": (
                        best["match"].id
                    ),
                    "decision": (
                        ResolutionDecision.ACCEPTED
                    ),
                    "resolution_method": (
                        ResolutionMethod.FUZZY
                    ),
                    "confidence": (
                        best["direct"]
                    ),
                    "is_verified": False,
                    "evidence": {
                        "source_snapshot_id": (
                            snapshot.id
                        ),
                        "resolver": (
                            "jleague_v1"
                        ),
                    },
                    "last_seen_at": now,
                },
            )

        print()
        print("=" * 100)
        print("SUMMARY")
        print("=" * 100)

        for key, value in stats.items():
            print(
                f"{key:20}",
                value,
            )

        if not opts["apply"]:
            print()
            print(
                "READ ONLY — use --apply "
                "after forensic review"
            )
