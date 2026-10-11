from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand
from django.utils import timezone

from provider_data.adapters.bsd_football import BSDClient
from provider_data.models import (
    Provider,
    ProviderMatchLink,
)


LEAGUE_NAMES = {
    "49": "J1 League",
    "50": "K League 1",
    "51": "Emperor Cup",
    "52": "Chinese Super League",
}


def nonempty(value):
    return value not in (
        None,
        "",
        [],
        {},
    )


def size(value):
    if value is None:
        return 0

    if isinstance(value, (list, dict)):
        return len(value)

    return 1


def spread_sample(rows, n):
    rows = list(rows)

    if not rows:
        return []

    if n <= 0 or len(rows) <= n:
        return rows

    if n == 1:
        return [
            rows[len(rows) // 2]
        ]

    indexes = []

    for i in range(n):
        index = round(
            i * (len(rows) - 1)
            / (n - 1)
        )

        if index not in indexes:
            indexes.append(index)

    return [
        rows[i]
        for i in indexes
    ]


def unavailable_count(payload):
    if not isinstance(payload, dict):
        return 0

    value = payload.get(
        "unavailable_players"
    )

    if isinstance(value, list):
        return len(value)

    if isinstance(value, dict):
        total = 0

        for side in (
            "home",
            "away",
        ):
            rows = value.get(side)

            if isinstance(rows, list):
                total += len(rows)

        return total

    return 0


def lineup_info(payload):
    result = {
        "nonempty": False,
        "status": "",
        "home_xi": 0,
        "away_xi": 0,
        "home_bench": 0,
        "away_bench": 0,
        "player_ids": 0,
        "players_total": 0,
        "full_xi": False,
        "formations": 0,
        "unavailable": 0,
    }

    if not isinstance(payload, dict):
        return result

    result["status"] = str(
        payload.get(
            "lineup_status"
        )
        or ""
    )

    result["unavailable"] = (
        unavailable_count(payload)
    )

    block = payload.get(
        "lineups"
    )

    if not isinstance(block, dict):
        return result

    for side in (
        "home",
        "away",
    ):
        team = block.get(side)

        if not isinstance(team, dict):
            continue

        players = team.get(
            "players"
        )

        bench = team.get(
            "substitutes"
        )

        if not isinstance(
            players,
            list,
        ):
            players = []

        if not isinstance(
            bench,
            list,
        ):
            bench = []

        result[
            f"{side}_xi"
        ] = len(players)

        result[
            f"{side}_bench"
        ] = len(bench)

        if team.get("formation"):
            result["formations"] += 1

        for player in (
            players + bench
        ):
            if not isinstance(
                player,
                dict,
            ):
                continue

            result[
                "players_total"
            ] += 1

            if (
                player.get("id")
                is not None
                or player.get(
                    "player_id"
                )
                is not None
            ):
                result[
                    "player_ids"
                ] += 1

    result["full_xi"] = (
        result["home_xi"] >= 11
        and result["away_xi"] >= 11
    )

    result["nonempty"] = (
        result["home_xi"] > 0
        or result["away_xi"] > 0
    )

    return result


def stats_info(payload):
    result = {
        "nonempty": False,
        "stats_rows": 0,
        "shotmap": 0,
        "positions": 0,
        "momentum": 0,
        "xg_estimated": False,
        "xg_per_minute": 0,
    }

    if not isinstance(payload, dict):
        return result

    result["stats_rows"] = size(
        payload.get("stats")
    )

    result["shotmap"] = size(
        payload.get("shotmap")
    )

    result["positions"] = size(
        payload.get(
            "average_positions"
        )
    )

    result["momentum"] = size(
        payload.get("momentum")
    )

    result["xg_per_minute"] = size(
        payload.get(
            "xg_per_minute"
        )
    )

    result["xg_estimated"] = nonempty(
        payload.get(
            "xg_estimated"
        )
    )

    result["nonempty"] = any(
        (
            result["stats_rows"],
            result["shotmap"],
            result["positions"],
            result["momentum"],
            result["xg_per_minute"],
            result["xg_estimated"],
        )
    )

    return result


class Command(BaseCommand):
    help = (
        "Read-only stratified audit of "
        "BSD historical enrichment coverage."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--per-group",
            type=int,
            default=5,
            help=(
                "Samples per BSD league/year."
            ),
        )

        parser.add_argument(
            "--league-id",
            action="append",
            dest="league_ids",
        )

        parser.add_argument(
            "--min-year",
            type=int,
        )

        parser.add_argument(
            "--max-year",
            type=int,
        )

        parser.add_argument(
            "--sleep",
            type=float,
            default=0.12,
        )

        parser.add_argument(
            "--json-output",
            default=(
                "/tmp/"
                "bsd_enrichment_audit.json"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        provider = (
            Provider.objects.get(
                slug="bsd_football"
            )
        )

        qs = (
            ProviderMatchLink.objects
            .filter(
                provider=provider,
                is_safe=True,
                source_kickoff__lt=(
                    timezone.now()
                ),
                match__home_score__isnull=False,
                match__away_score__isnull=False,
            )
            .select_related(
                "match",
                "match__home_team",
                "match__away_team",
            )
            .order_by(
                "source_kickoff",
                "id",
            )
        )

        if options["league_ids"]:
            qs = qs.filter(
                external_tournament_id__in=[
                    str(x)
                    for x
                    in options[
                        "league_ids"
                    ]
                ]
            )

        groups = defaultdict(list)

        for link in qs:
            if (
                link.source_kickoff
                is None
            ):
                continue

            year = (
                link.source_kickoff.year
            )

            if (
                options["min_year"]
                and year
                < options["min_year"]
            ):
                continue

            if (
                options["max_year"]
                and year
                > options["max_year"]
            ):
                continue

            key = (
                str(
                    link.external_tournament_id
                ),
                year,
            )

            groups[key].append(
                link
            )

        samples = []

        for key in sorted(groups):
            selected = spread_sample(
                groups[key],
                options["per_group"],
            )

            for link in selected:
                samples.append(
                    (
                        key,
                        link,
                    )
                )

        print("=" * 132)
        print(
            "BSD HISTORICAL ENRICHMENT "
            "COVERAGE AUDIT v1"
        )
        print("=" * 132)

        print(
            "safe settled links:",
            qs.count(),
        )

        print(
            "league/year groups:",
            len(groups),
        )

        print(
            "sample matches:",
            len(samples),
        )

        print(
            "planned HTTP requests:",
            len(samples) * 2,
        )

        client = BSDClient()

        global_c = Counter()
        group_c = defaultdict(
            Counter
        )

        lineup_statuses = Counter()

        player_keys = Counter()
        player_stat_keys = Counter()
        shot_keys = Counter()

        detailed_rows = []

        for index, (
            group_key,
            link,
        ) in enumerate(
            samples,
            start=1,
        ):
            league_id, year = (
                group_key
            )

            event_id = (
                link.external_match_id
            )

            counters = group_c[
                group_key
            ]

            counters["sample"] += 1
            global_c["sample"] += 1

            # -----------------------------------------------------
            # STATS
            # -----------------------------------------------------

            stats_response = client.get(
                f"/events/{event_id}/stats/"
            )

            global_c[
                "requests"
            ] += 1

            counters[
                "requests"
            ] += 1

            stats_payload = (
                stats_response.payload
            )

            if (
                stats_response.status
                == 200
            ):
                global_c[
                    "stats_200"
                ] += 1

                counters[
                    "stats_200"
                ] += 1
            else:
                global_c[
                    "stats_http_error"
                ] += 1

                counters[
                    "stats_http_error"
                ] += 1

            si = stats_info(
                stats_payload
            )

            if si["nonempty"]:
                global_c[
                    "stats_nonempty"
                ] += 1

                counters[
                    "stats_nonempty"
                ] += 1

            if si["shotmap"]:
                global_c[
                    "shotmap"
                ] += 1

                counters[
                    "shotmap"
                ] += 1

            if si[
                "xg_estimated"
            ]:
                global_c[
                    "xg_estimated"
                ] += 1

                counters[
                    "xg_estimated"
                ] += 1

            if si[
                "xg_per_minute"
            ]:
                global_c[
                    "xg_per_minute"
                ] += 1

                counters[
                    "xg_per_minute"
                ] += 1

            if si["positions"]:
                global_c[
                    "positions"
                ] += 1

                counters[
                    "positions"
                ] += 1

            if si["momentum"]:
                global_c[
                    "momentum"
                ] += 1

                counters[
                    "momentum"
                ] += 1

            if isinstance(
                stats_payload,
                dict,
            ):
                shotmap = (
                    stats_payload.get(
                        "shotmap"
                    )
                )

                if isinstance(
                    shotmap,
                    list,
                ):
                    for shot in (
                        shotmap
                    ):
                        if isinstance(
                            shot,
                            dict,
                        ):
                            shot_keys.update(
                                shot.keys()
                            )

            time.sleep(
                max(
                    options["sleep"],
                    0,
                )
            )

            # -----------------------------------------------------
            # LINEUPS
            # -----------------------------------------------------

            lineup_response = (
                client.get(
                    f"/events/{event_id}/"
                    "lineups/"
                )
            )

            global_c[
                "requests"
            ] += 1

            counters[
                "requests"
            ] += 1

            lineup_payload = (
                lineup_response.payload
            )

            if (
                lineup_response.status
                == 200
            ):
                global_c[
                    "lineups_200"
                ] += 1

                counters[
                    "lineups_200"
                ] += 1
            else:
                global_c[
                    "lineups_http_error"
                ] += 1

                counters[
                    "lineups_http_error"
                ] += 1

            li = lineup_info(
                lineup_payload
            )

            if li["nonempty"]:
                global_c[
                    "lineups_nonempty"
                ] += 1

                counters[
                    "lineups_nonempty"
                ] += 1

            if li["full_xi"]:
                global_c[
                    "full_xi"
                ] += 1

                counters[
                    "full_xi"
                ] += 1

            if (
                li["formations"]
                == 2
            ):
                global_c[
                    "formations"
                ] += 1

                counters[
                    "formations"
                ] += 1

            if li[
                "unavailable"
            ]:
                global_c[
                    "unavailable"
                ] += 1

                counters[
                    "unavailable"
                ] += 1

            if li["status"]:
                lineup_statuses[
                    li["status"]
                ] += 1

            if (
                li["players_total"]
                and li[
                    "player_ids"
                ]
                == li[
                    "players_total"
                ]
            ):
                global_c[
                    "all_player_ids"
                ] += 1

                counters[
                    "all_player_ids"
                ] += 1

            # Discover player payload schema.
            if isinstance(
                lineup_payload,
                dict,
            ):
                block = (
                    lineup_payload.get(
                        "lineups"
                    )
                )

                if isinstance(
                    block,
                    dict,
                ):
                    for side in (
                        "home",
                        "away",
                    ):
                        team = block.get(
                            side
                        )

                        if not isinstance(
                            team,
                            dict,
                        ):
                            continue

                        players = []

                        for key in (
                            "players",
                            "substitutes",
                        ):
                            value = (
                                team.get(key)
                            )

                            if isinstance(
                                value,
                                list,
                            ):
                                players.extend(
                                    value
                                )

                        for player in (
                            players
                        ):
                            if not isinstance(
                                player,
                                dict,
                            ):
                                continue

                            player_keys.update(
                                player.keys()
                            )

                            for sk in (
                                "stats",
                                "statistics",
                            ):
                                value = (
                                    player.get(
                                        sk
                                    )
                                )

                                if isinstance(
                                    value,
                                    dict,
                                ):
                                    player_stat_keys.update(
                                        value.keys()
                                    )

            detailed_rows.append(
                {
                    "league_id": (
                        league_id
                    ),
                    "league_name": (
                        LEAGUE_NAMES.get(
                            league_id,
                            "",
                        )
                    ),
                    "year": year,
                    "event_id": (
                        event_id
                    ),
                    "canonical_match_id": (
                        link.match_id
                    ),
                    "kickoff": (
                        link.source_kickoff
                        .isoformat()
                    ),
                    "stats_http": (
                        stats_response.status
                    ),
                    "stats": si,
                    "lineups_http": (
                        lineup_response.status
                    ),
                    "lineups": li,
                }
            )

            time.sleep(
                max(
                    options["sleep"],
                    0,
                )
            )

            if (
                index % 25 == 0
                or index
                == len(samples)
            ):
                print(
                    f"probe "
                    f"{index}/"
                    f"{len(samples)}"
                )

        # =========================================================
        # REPORT
        # =========================================================

        print()
        print("=" * 132)
        print("GLOBAL")
        print("=" * 132)

        n = global_c["sample"]

        def pct(key):
            return (
                100.0
                * global_c[key]
                / n
                if n
                else 0.0
            )

        for key in (
            "stats_200",
            "stats_nonempty",
            "shotmap",
            "xg_estimated",
            "xg_per_minute",
            "positions",
            "momentum",
            "lineups_200",
            "lineups_nonempty",
            "full_xi",
            "formations",
            "all_player_ids",
            "unavailable",
        ):
            print(
                f"{key:25} "
                f"{global_c[key]:5}/"
                f"{n:<5} "
                f"{pct(key):7.2f}%"
            )

        print()
        print(
            "lineup statuses:",
            dict(
                lineup_statuses
            ),
        )

        print()
        print("=" * 132)
        print("BY LEAGUE / YEAR")
        print("=" * 132)

        print(
            f"{'LEAGUE':22} "
            f"{'YEAR':>5} "
            f"{'N':>4} "
            f"{'STATS':>7} "
            f"{'SHOT':>7} "
            f"{'XG':>7} "
            f"{'LINEUP':>7} "
            f"{'XI':>7} "
            f"{'PIDS':>7}"
        )

        for (
            league_id,
            year,
        ) in sorted(groups):

            c = group_c[
                (
                    league_id,
                    year,
                )
            ]

            n = c["sample"]

            if not n:
                continue

            def rate(key):
                return (
                    100.0
                    * c[key]
                    / n
                )

            print(
                f"{LEAGUE_NAMES.get(league_id, league_id):22} "
                f"{year:5} "
                f"{n:4} "
                f"{rate('stats_nonempty'):6.1f}% "
                f"{rate('shotmap'):6.1f}% "
                f"{rate('xg_estimated'):6.1f}% "
                f"{rate('lineups_nonempty'):6.1f}% "
                f"{rate('full_xi'):6.1f}% "
                f"{rate('all_player_ids'):6.1f}%"
            )

        print()
        print("=" * 132)
        print("DISCOVERED SHAPES")
        print("=" * 132)

        print()
        print("SHOTMAP KEYS")

        for key, count in (
            shot_keys.most_common()
        ):
            print(
                f"{key:35}",
                count,
            )

        print()
        print("LINEUP PLAYER KEYS")

        for key, count in (
            player_keys.most_common()
        ):
            print(
                f"{key:35}",
                count,
            )

        print()
        print(
            "NESTED PLAYER STAT KEYS"
        )

        for key, count in (
            player_stat_keys
            .most_common()
        ):
            print(
                f"{key:35}",
                count,
            )

        output = Path(
            options["json_output"]
        )

        output.write_text(
            json.dumps(
                {
                    "generated_at": (
                        timezone.now()
                        .isoformat()
                    ),
                    "per_group": (
                        options[
                            "per_group"
                        ]
                    ),
                    "sample_count": (
                        len(samples)
                    ),
                    "global": dict(
                        global_c
                    ),
                    "lineup_statuses": dict(
                        lineup_statuses
                    ),
                    "shotmap_keys": dict(
                        shot_keys
                    ),
                    "player_keys": dict(
                        player_keys
                    ),
                    "player_stat_keys": dict(
                        player_stat_keys
                    ),
                    "rows": (
                        detailed_rows
                    ),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        print()
        print(
            "JSON:",
            output,
        )

        print()
        print(
            "READ ONLY — "
            "NO DATABASE WRITES"
        )
