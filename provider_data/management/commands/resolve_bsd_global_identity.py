from __future__ import annotations

import hashlib
import json
import shutil
import unicodedata

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone as dt_timezone
from difflib import SequenceMatcher
from pathlib import Path

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.utils.dateparse import parse_datetime

from football.models import ExternalTeamId, ExternalTournamentId, Match, Team, Tournament
from provider_data.models import (
    Provider,
    ProviderEntityLink,
    ProviderMatchLink,
)


def verified_bsd_team_anchors(provider):
    """Team-first confirmed links supply match resolver anchors.

    Keep canonical namespace anchored to an existing API-Football team ID.
    Unverified, unresolved, wrong-typed and conflicting links are ignored.
    No provider HTTP and no write.
    """
    api_team_ids = set(ExternalTeamId.objects.filter(
        provider="api_football",
    ).values_list("team_id", flat=True))
    team_ct = ContentType.objects.get_for_model(Team)
    result = defaultdict(set)
    for eid, tid in ProviderEntityLink.objects.filter(
        provider=provider, entity_type="team",
        is_verified=True, decision="accepted",
        canonical_content_type=team_ct,
        canonical_object_id__isnull=False,
    ).values_list("external_id", "canonical_object_id").iterator(
        chunk_size=1000,
    ):
        if tid in api_team_ids:
            result[str(eid)].add(tid)
    return result


def verified_bsd_tournament_anchors(provider):
    """Verified native BSD league ID -> API-backed canonical tournament."""
    api_tournament_ids = set(ExternalTournamentId.objects.filter(
        provider="api_football",
    ).values_list("tournament_id", flat=True))
    ct = ContentType.objects.get_for_model(Tournament)
    links = ProviderEntityLink.objects.filter(
        provider=provider, entity_type="tournament",
        decision="accepted", is_verified=True,
        canonical_content_type=ct, canonical_object_id__isnull=False,
    ).values_list("external_id", "canonical_object_id")
    out = defaultdict(set)
    for native_id, canonical_id in links.iterator(chunk_size=1000):
        if canonical_id in api_tournament_ids:
            out[str(native_id)].add(canonical_id)
    return out


VERSION = "bsd_global_identity_v3"

WINDOW_SECONDS = 1800
SEED_DT = 300
PROPAGATION_DT = 900

DROP_TOKENS = {
    "fc", "cf", "afc", "sc", "ac", "fk", "sk",
    "cd", "ud", "club", "football", "futbol",
}


def norm(value):
    s = str(value or "").strip().casefold()

    s = unicodedata.normalize(
        "NFKD",
        s,
    )

    s = "".join(
        ch
        for ch in s
        if not unicodedata.combining(ch)
    )

    s = "".join(
        ch if ch.isalnum() else " "
        for ch in s
    )

    return " ".join(
        token
        for token in s.split()
        if token not in DROP_TOKENS
    )


def sim(a, b):
    a = norm(a)
    b = norm(b)

    if not a or not b:
        return 0.0

    if a == b:
        return 1.0

    return SequenceMatcher(
        None,
        a,
        b,
    ).ratio()


def parse_dt(value):
    if not value:
        return None

    if isinstance(value, datetime):
        dt = value
    else:
        dt = parse_datetime(
            str(value)
        )

    if dt is None:
        return None

    if dt.tzinfo is None:
        dt = dt.replace(
            tzinfo=dt_timezone.utc
        )

    return dt.astimezone(
        dt_timezone.utc
    )


def int_or_none(value):
    if value in (
        None,
        "",
    ):
        return None

    try:
        return int(value)
    except (
        TypeError,
        ValueError,
    ):
        return None


def unique_map(targets):
    return {
        external_id: next(iter(values))
        for external_id, values in targets.items()
        if len(values) == 1
    }


def strict_verified_pair(candidate):
    """Both independently verified native team IDs, exact sides and kickoff.

    Team name likeness is not evidence once both provider-native club
    identities have been confirmed. A conflicting match score or league,
    nonunique fixture, or >5-minute kickoff drift still rejects the pair.
    """
    return (
        candidate["confirmed_pair"] is True
        and candidate["id_hits"] == 2
        and candidate["id_conflicts"] == 0
        and candidate["league_conflict"] is False
        and candidate["score_match"] is not False
        and candidate["dt"] <= SEED_DT
    )


def month_bounds(month):
    year, mon = map(
        int,
        month.split("-"),
    )

    start = datetime(
        year,
        mon,
        1,
        tzinfo=dt_timezone.utc,
    )

    if mon == 12:
        end = datetime(
            year + 1,
            1,
            1,
            tzinfo=dt_timezone.utc,
        )
    else:
        end = datetime(
            year,
            mon + 1,
            1,
            tzinfo=dt_timezone.utc,
        )

    return (
        start - timedelta(
            seconds=WINDOW_SECONDS
        ),
        end + timedelta(
            seconds=WINDOW_SECONDS
        ),
    )


class Command(BaseCommand):
    help = (
        "Memory-safe, resumable BSD global identity audit. "
        "NO database writes."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--state-dir",
            default=(
                "/var/tmp/"
                "magicscore_bsd_identity_v3"
            ),
        )

        parser.add_argument(
            "--max-passes",
            type=int,
            default=5,
        )

        parser.add_argument(
            "--reset",
            action="store_true",
        )

        parser.add_argument(
            "--spool-only",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        provider = Provider.objects.get(
            slug="bsd_football"
        )

        state_dir = Path(
            options["state_dir"]
        )

        spool_dir = (
            state_dir
            / "spool"
        )

        manifest_path = (
            spool_dir
            / "manifest.json"
        )

        if options["reset"]:
            shutil.rmtree(
                state_dir,
                ignore_errors=True,
            )

        state_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        current_catalog_count = (
            ProviderEntityLink.objects
            .filter(
                provider=provider,
                entity_type="match",
            )
            .count()
        )

        existing_safe_count = (
            ProviderMatchLink.objects
            .filter(
                provider=provider,
                is_safe=True,
            )
            .count()
        )
        # A new confirmed team identity must re-run match-resolution passes,
        # but the existing monthly event spool need not be reconstructed.
        verified_teams = verified_bsd_team_anchors(provider)
        verified_tournaments = verified_bsd_tournament_anchors(provider)
        anchor_digest = hashlib.sha256(json.dumps({
            "teams": sorted(
                (eid, sorted(ids)) for eid, ids in verified_teams.items()
            ),
            "tournaments": sorted(
                (eid, sorted(ids))
                for eid, ids in verified_tournaments.items()
            ),
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

        rebuild_spool = True

        if manifest_path.exists():
            manifest = json.loads(
                manifest_path.read_text(
                    encoding="utf-8"
                )
            )

            rebuild_spool = not (
                manifest.get(
                    "catalog_count"
                )
                == current_catalog_count
                and manifest.get(
                    "existing_safe_count"
                )
                == existing_safe_count
            )
            if (not rebuild_spool and
                    manifest.get("team_anchor_digest") != anchor_digest):
                for stale_pass in state_dir.glob("pass_*"):
                    shutil.rmtree(stale_pass, ignore_errors=True)
                manifest["team_anchor_digest"] = anchor_digest
                manifest_path.write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )

        if rebuild_spool:
            print(
                "=" * 120
            )
            print(
                "BUILDING MONTHLY SPOOL"
            )
            print(
                "=" * 120
            )

            shutil.rmtree(
                spool_dir,
                ignore_errors=True,
            )

            # Old pass state is invalid if catalog changed.
            for p in state_dir.glob(
                "pass_*"
            ):
                shutil.rmtree(
                    p,
                    ignore_errors=True,
                )

            spool_dir.mkdir(
                parents=True,
                exist_ok=True,
            )

            existing_external = set(
                ProviderMatchLink.objects
                .filter(
                    provider=provider,
                    is_safe=True,
                )
                .values_list(
                    "external_match_id",
                    flat=True,
                )
            )

            handles = {}
            month_counts = Counter()
            bad_kickoff = 0
            total = 0

            try:
                qs = (
                    ProviderEntityLink.objects
                    .filter(
                        provider=provider,
                        entity_type="match",
                    )
                    .values(
                        "external_id",
                        "external_name",
                        "evidence",
                    )
                    .iterator(
                        chunk_size=5000
                    )
                )

                for row in qs:
                    eid = str(
                        row["external_id"]
                    )

                    if (
                        eid
                        in existing_external
                    ):
                        continue

                    evidence = (
                        row["evidence"]
                        or {}
                    )

                    kickoff = parse_dt(
                        evidence.get(
                            "kickoff"
                        )
                    )

                    if kickoff is None:
                        bad_kickoff += 1
                        continue

                    month = kickoff.strftime(
                        "%Y-%m"
                    )

                    if month not in handles:
                        handles[month] = open(
                            spool_dir
                            / f"{month}.jsonl",
                            "a",
                            encoding="utf-8",
                        )

                    obj = {
                        "eid": eid,
                        "kickoff": (
                            kickoff.isoformat()
                        ),
                        "home_id": str(
                            evidence.get(
                                "home_team_id"
                            )
                            or ""
                        ),
                        "away_id": str(
                            evidence.get(
                                "away_team_id"
                            )
                            or ""
                        ),
                        "home": str(
                            evidence.get(
                                "home_name"
                            )
                            or ""
                        ),
                        "away": str(
                            evidence.get(
                                "away_name"
                            )
                            or ""
                        ),
                        "league_id": str(
                            evidence.get(
                                "league_id"
                            )
                            or ""
                        ),
                        "season_id": str(
                            evidence.get(
                                "season_id"
                            )
                            or ""
                        ),
                        "home_score": (
                            int_or_none(
                                evidence.get(
                                    "home_score"
                                )
                            )
                        ),
                        "away_score": (
                            int_or_none(
                                evidence.get(
                                    "away_score"
                                )
                            )
                        ),
                    }

                    handles[
                        month
                    ].write(
                        json.dumps(
                            obj,
                            ensure_ascii=False,
                            separators=(
                                ",",
                                ":",
                            ),
                        )
                        + "\n"
                    )

                    month_counts[
                        month
                    ] += 1

                    total += 1

                    if (
                        total % 25000
                        == 0
                    ):
                        print(
                            f"spooled: "
                            f"{total}"
                        )

            finally:
                for handle in (
                    handles.values()
                ):
                    handle.close()

            manifest = {
                "version": VERSION,
                "catalog_count": (
                    current_catalog_count
                ),
                "team_anchor_digest": anchor_digest,
                "existing_safe_count": (
                    existing_safe_count
                ),
                "spooled_count": total,
                "bad_kickoff": (
                    bad_kickoff
                ),
                "months": dict(
                    sorted(
                        month_counts.items()
                    )
                ),
            }

            manifest_path.write_text(
                json.dumps(
                    manifest,
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

        else:
            manifest = json.loads(
                manifest_path.read_text(
                    encoding="utf-8"
                )
            )

        print()
        print(
            "=" * 120
        )
        print(
            "BSD GLOBAL IDENTITY v3"
        )
        print(
            "=" * 120
        )

        print(
            "catalog:",
            current_catalog_count,
        )

        print(
            "existing SAFE:",
            existing_safe_count,
        )

        print(
            "spooled unresolved:",
            manifest[
                "spooled_count"
            ],
        )

        print(
            "bad kickoff:",
            manifest[
                "bad_kickoff"
            ],
        )

        print(
            "months:",
            len(
                manifest["months"]
            ),
        )

        if options["spool_only"]:
            print(
                "\nSPOOL ONLY COMPLETE"
            )
            return

        # ============================================================
        # INITIAL KNOWLEDGE
        # ============================================================

        claimed_canonical = set()
        accepted_external = set()

        team_targets = defaultdict(
            set
        )

        league_targets = defaultdict(
            set
        )

        existing = (
            ProviderMatchLink.objects
            .filter(
                provider=provider,
                is_safe=True,
            )
            .values(
                "external_match_id",
                "external_home_team_id",
                "external_away_team_id",
                "external_tournament_id",
                "match_id",
                "match__home_team_id",
                "match__away_team_id",
                "match__tournament_id",
            )
            .iterator(
                chunk_size=5000
            )
        )

        for row in existing:
            accepted_external.add(
                str(
                    row[
                        "external_match_id"
                    ]
                )
            )

            claimed_canonical.add(
                row["match_id"]
            )

            home_id = str(
                row[
                    "external_home_team_id"
                ]
                or ""
            )

            away_id = str(
                row[
                    "external_away_team_id"
                ]
                or ""
            )

            league_id = str(
                row[
                    "external_tournament_id"
                ]
                or ""
            )

            if home_id:
                team_targets[
                    home_id
                ].add(
                    row[
                        "match__home_team_id"
                    ]
                )

            if away_id:
                team_targets[
                    away_id
                ].add(
                    row[
                        "match__away_team_id"
                    ]
                )

            if league_id:
                league_targets[
                    league_id
                ].add(
                    row[
                        "match__tournament_id"
                    ]
                )

        # Bootstrap TEAM identities independently established from the
        # BSD native catalog + API-Football native team map. Existing
        # fixture-based anchors remain; disagreements create a multi-target
        # set and are excluded by unique_map(), never silently overwritten.
        for native_team_id, canonical_ids in verified_teams.items():
            team_targets[native_team_id].update(canonical_ids)
        independently_verified_teams = unique_map(verified_teams)
        # Independently verified BSD ↔ API tournament identities are
        # constraints, not a reason to silently overwrite contradictory
        # fixture-derived league evidence.
        for native_id, canonical_ids in verified_tournaments.items():
            league_targets[native_id].update(canonical_ids)

        safe_new_by_league = (
            Counter()
        )

        completed_passes = []

        # Rehydrate completed pass checkpoints.
        for pass_no in range(
            1,
            options["max_passes"]
            + 1,
        ):
            pass_dir = (
                state_dir
                / f"pass_{pass_no:02}"
            )

            complete_path = (
                pass_dir
                / "complete.json"
            )

            accepted_path = (
                pass_dir
                / "accepted.jsonl"
            )

            if not (
                complete_path.exists()
                and accepted_path.exists()
            ):
                break

            meta = json.loads(
                complete_path.read_text(
                    encoding="utf-8"
                )
            )

            completed_passes.append(
                meta
            )

            with open(
                accepted_path,
                encoding="utf-8",
            ) as fh:
                for line in fh:
                    if not line.strip():
                        continue

                    item = json.loads(
                        line
                    )

                    eid = str(
                        item[
                            "external_match_id"
                        ]
                    )

                    cid = int(
                        item[
                            "canonical_match_id"
                        ]
                    )

                    accepted_external.add(
                        eid
                    )

                    claimed_canonical.add(
                        cid
                    )

                    home_id = str(
                        item.get(
                            "external_home_team_id"
                        )
                        or ""
                    )

                    away_id = str(
                        item.get(
                            "external_away_team_id"
                        )
                        or ""
                    )

                    league_id = str(
                        item.get(
                            "external_tournament_id"
                        )
                        or ""
                    )

                    if home_id:
                        team_targets[
                            home_id
                        ].add(
                            item[
                                "canonical_home_team_id"
                            ]
                        )

                    if away_id:
                        team_targets[
                            away_id
                        ].add(
                            item[
                                "canonical_away_team_id"
                            ]
                        )

                    if league_id:
                        league_targets[
                            league_id
                        ].add(
                            item[
                                "canonical_tournament_id"
                            ]
                        )

                    safe_new_by_league[
                        league_id
                    ] += 1

        months = sorted(
            manifest["months"],
            reverse=True,
        )

        # ============================================================
        # SCORING
        # ============================================================

        def candidate_score(
            event,
            row,
            team_map,
            league_map,
        ):
            dt = abs(
                int(
                    (
                        row[
                            "start_timestamp"
                        ]
                        - event[
                            "_kickoff"
                        ]
                    ).total_seconds()
                )
            )

            direct = (
                sim(
                    event["home"],
                    row[
                        "home_team__name"
                    ],
                )
                + sim(
                    event["away"],
                    row[
                        "away_team__name"
                    ],
                )
            ) / 2.0

            reverse = (
                sim(
                    event["home"],
                    row[
                        "away_team__name"
                    ],
                )
                + sim(
                    event["away"],
                    row[
                        "home_team__name"
                    ],
                )
            ) / 2.0

            score_match = None

            if (
                event[
                    "home_score"
                ]
                is not None
                and event[
                    "away_score"
                ]
                is not None
                and row[
                    "home_score"
                ]
                is not None
                and row[
                    "away_score"
                ]
                is not None
            ):
                score_match = (
                    event[
                        "home_score"
                    ]
                    == row[
                        "home_score"
                    ]
                    and event[
                        "away_score"
                    ]
                    == row[
                        "away_score"
                    ]
                )

            id_hits = 0
            id_conflicts = 0

            mapped_home = team_map.get(
                event["home_id"]
            )

            mapped_away = team_map.get(
                event["away_id"]
            )

            if mapped_home is not None:
                if (
                    mapped_home
                    == row["home_team_id"]
                ):
                    id_hits += 1
                else:
                    id_conflicts += 1

            if mapped_away is not None:
                if (
                    mapped_away
                    == row["away_team_id"]
                ):
                    id_hits += 1
                else:
                    id_conflicts += 1

            mapped_league = (
                league_map.get(
                    event["league_id"]
                )
            )

            league_match = (
                mapped_league is not None
                and mapped_league
                == row["tournament_id"]
            )

            league_conflict = (
                mapped_league is not None
                and mapped_league
                != row["tournament_id"]
            )

            confirmed_pair = (
                event["home_id"] != event["away_id"]
                and independently_verified_teams.get(event["home_id"])
                == row["home_team_id"]
                and independently_verified_teams.get(event["away_id"])
                == row["away_team_id"]
            )

            return {
                "row": row,
                "dt": dt,
                "confirmed_pair": confirmed_pair,
                "direct": direct,
                "reverse": reverse,
                "score_match": (
                    score_match
                ),
                "id_hits": id_hits,
                "id_conflicts": (
                    id_conflicts
                ),
                "league_match": (
                    league_match
                ),
                "league_conflict": (
                    league_conflict
                ),
            }

        def safe_seed(best):
            if (best["score_match"] is False or best["id_conflicts"]
                    or best["league_conflict"]):
                return False

            # Unlike the legacy fuzzy-name seed, this strict bootstrap
            # is valid even for completely different translated names.
            # Both sides must be independently verified, near-exact in
            # time and unique among all canonical candidate fixtures.
            if strict_verified_pair(best):
                return best["verified_pair_options"] == 1

            if (
                best["direct"]
                <= best["reverse"]
                + 0.08
            ):
                return False

            if (
                best["dt"]
                <= SEED_DT
                and best[
                    "direct"
                ] >= 0.94
                and best[
                    "candidate_margin"
                ] >= 0.06
            ):
                return True

            if (
                best["dt"]
                <= SEED_DT
                and best[
                    "direct"
                ] >= 0.88
                and best[
                    "score_match"
                ] is True
                and best[
                    "candidate_margin"
                ] >= 0.08
            ):
                return True

            return False

        def safe_propagated(
            best,
        ):
            if (
                best[
                    "score_match"
                ]
                is False
            ):
                return False

            if (
                best[
                    "id_conflicts"
                ] > 0
                or best[
                    "league_conflict"
                ]
            ):
                return False

            if (
                best["id_hits"] == 2
                and best["dt"]
                <= PROPAGATION_DT
                and best[
                    "direct"
                ] >= 0.45
                and best[
                    "direct"
                ] > best[
                    "reverse"
                ]
            ):
                return True

            if (
                best["id_hits"] >= 1
                and best[
                    "league_match"
                ]
                and best["dt"]
                <= PROPAGATION_DT
                and best[
                    "direct"
                ] >= 0.78
                and best[
                    "candidate_margin"
                ] >= 0.05
                and best[
                    "direct"
                ] > best[
                    "reverse"
                ] + 0.05
            ):
                return True

            return False

        # ============================================================
        # PASSES
        # ============================================================

        for pass_no in range(
            1,
            options["max_passes"]
            + 1,
        ):
            pass_dir = (
                state_dir
                / f"pass_{pass_no:02}"
            )

            complete_path = (
                pass_dir
                / "complete.json"
            )

            accepted_path = (
                pass_dir
                / "accepted.jsonl"
            )

            if complete_path.exists():
                print(
                    f"PASS {pass_no:02}: "
                    "checkpoint already complete"
                )
                continue

            pass_dir.mkdir(
                parents=True,
                exist_ok=True,
            )

            team_map = unique_map(
                team_targets
            )

            league_map = unique_map(
                league_targets
            )

            print()
            print(
                "=" * 120
            )
            print(
                f"PASS {pass_no:02}"
            )
            print(
                "=" * 120
            )

            print(
                "team map:",
                len(team_map),
                "| league map:",
                len(league_map),
                "| claimed canonical:",
                len(
                    claimed_canonical
                ),
            )

            for index, month in enumerate(
                months,
                start=1,
            ):
                proposal_path = (
                    pass_dir
                    / f"{month}.jsonl"
                )

                if proposal_path.exists():
                    continue

                tmp_path = (
                    pass_dir
                    / f"{month}.tmp"
                )

                source_path = (
                    spool_dir
                    / f"{month}.jsonl"
                )

                events = []

                with open(
                    source_path,
                    encoding="utf-8",
                ) as fh:
                    for line in fh:
                        event = json.loads(
                            line
                        )

                        if (
                            event["eid"]
                            in accepted_external
                        ):
                            continue

                        event[
                            "_kickoff"
                        ] = parse_dt(
                            event["kickoff"]
                        )

                        events.append(
                            event
                        )

                start, end = (
                    month_bounds(
                        month
                    )
                )

                canonical = list(
                    Match.objects
                    .filter(
                        start_timestamp__gte=(
                            start
                        ),
                        start_timestamp__lt=(
                            end
                        ),
                    )
                    .values(
                        "id",
                        "start_timestamp",
                        "home_team_id",
                        "away_team_id",
                        "home_team__name",
                        "away_team__name",
                        "tournament_id",
                        "tournament__name",
                        "home_score",
                        "away_score",
                    )
                    .order_by(
                        "start_timestamp"
                    )
                )

                times = [
                    row[
                        "start_timestamp"
                    ].timestamp()
                    for row in canonical
                ]

                proposals = 0

                with open(
                    tmp_path,
                    "w",
                    encoding="utf-8",
                ) as out:
                    for event in events:
                        target = (
                            event[
                                "_kickoff"
                            ].timestamp()
                        )

                        left = bisect_left(
                            times,
                            target
                            - WINDOW_SECONDS,
                        )

                        right = bisect_right(
                            times,
                            target
                            + WINDOW_SECONDS,
                        )

                        scored = []

                        for row in (
                            canonical[
                                left:right
                            ]
                        ):
                            if (
                                row["id"]
                                in claimed_canonical
                            ):
                                continue

                            scored.append(
                                candidate_score(
                                    event,
                                    row,
                                    team_map,
                                    league_map,
                                )
                            )

                        if not scored:
                            continue

                        scored.sort(
                            key=lambda x: (
                                int(strict_verified_pair(x)),
                                x["id_hits"],
                                int(
                                    x[
                                        "league_match"
                                    ]
                                ),
                                int(
                                    x[
                                        "score_match"
                                    ]
                                    is True
                                ),
                                x["direct"],
                                -x["dt"],
                            ),
                            reverse=True,
                        )

                        # Two canonical fixtures with the same verified
                        # clubs inside the 5-minute window are ambiguous.
                        # Never fall back to fuzzy names for such a clash.
                        verified_pair_options = sum(
                            1 for x in scored if strict_verified_pair(x)
                        )
                        if verified_pair_options > 1:
                            continue
                        best = scored[0]
                        best["verified_pair_options"] = verified_pair_options

                        second_direct = max(
                            (
                                x["direct"]
                                for x
                                in scored[1:]
                            ),
                            default=0.0,
                        )

                        best[
                            "candidate_margin"
                        ] = (
                            best["direct"]
                            - second_direct
                        )

                        safe = (
                            safe_seed(
                                best
                            )
                            if pass_no == 1
                            else (
                                safe_propagated(
                                    best
                                )
                            )
                        )

                        if not safe:
                            continue

                        row = best["row"]

                        result = {
                            "external_match_id": (
                                event["eid"]
                            ),
                            "canonical_match_id": (
                                row["id"]
                            ),
                            "external_home_team_id": (
                                event["home_id"]
                            ),
                            "external_away_team_id": (
                                event["away_id"]
                            ),
                            "external_tournament_id": (
                                event[
                                    "league_id"
                                ]
                            ),
                            "external_home_name": (
                                event["home"]
                            ),
                            "external_away_name": (
                                event["away"]
                            ),
                            "source_kickoff": (
                                event[
                                    "kickoff"
                                ]
                            ),
                            "source_home_score": (
                                event[
                                    "home_score"
                                ]
                            ),
                            "source_away_score": (
                                event[
                                    "away_score"
                                ]
                            ),
                            "canonical_home_team_id": (
                                row[
                                    "home_team_id"
                                ]
                            ),
                            "canonical_away_team_id": (
                                row[
                                    "away_team_id"
                                ]
                            ),
                            "canonical_tournament_id": (
                                row[
                                    "tournament_id"
                                ]
                            ),
                            "direct_score": (
                                best[
                                    "direct"
                                ]
                            ),
                            "reverse_score": (
                                best[
                                    "reverse"
                                ]
                            ),
                            "margin": (
                                best[
                                    "candidate_margin"
                                ]
                            ),
                            "kickoff_delta_seconds": (
                                best["dt"]
                            ),
                            "score_match": (
                                best[
                                    "score_match"
                                ]
                            ),
                            "team_pair_verified": strict_verified_pair(best),
                            "id_hits": (
                                best[
                                    "id_hits"
                                ]
                            ),
                            "league_match": (
                                best[
                                    "league_match"
                                ]
                            ),
                            "pass": pass_no,
                        }

                        out.write(
                            json.dumps(
                                result,
                                ensure_ascii=False,
                                separators=(
                                    ",",
                                    ":",
                                ),
                            )
                            + "\n"
                        )

                        proposals += 1

                tmp_path.replace(
                    proposal_path
                )

                print(
                    f"  [{index:03}/"
                    f"{len(months):03}] "
                    f"{month} "
                    f"provider={len(events):6} "
                    f"canonical="
                    f"{len(canonical):6} "
                    f"proposals="
                    f"{proposals:5}"
                )

                # Explicitly release big monthly blocks.
                del events
                del canonical
                del times

            # ========================================================
            # GLOBAL COLLISION FILTER FOR THIS PASS
            # ========================================================

            canonical_counts = Counter()
            proposed_total = 0

            for month in months:
                path = (
                    pass_dir
                    / f"{month}.jsonl"
                )

                if not path.exists():
                    continue

                with open(
                    path,
                    encoding="utf-8",
                ) as fh:
                    for line in fh:
                        if not line.strip():
                            continue

                        item = json.loads(
                            line
                        )

                        canonical_counts[
                            int(
                                item[
                                    "canonical_match_id"
                                ]
                            )
                        ] += 1

                        proposed_total += 1

            collision_ids = {
                cid
                for cid, n
                in canonical_counts.items()
                if n > 1
            }

            gain = 0
            strict_team_pair_gain = 0

            with open(
                accepted_path,
                "w",
                encoding="utf-8",
            ) as accepted_out:
                for month in months:
                    path = (
                        pass_dir
                        / f"{month}.jsonl"
                    )

                    if not path.exists():
                        continue

                    with open(
                        path,
                        encoding="utf-8",
                    ) as fh:
                        for line in fh:
                            if not line.strip():
                                continue

                            item = (
                                json.loads(
                                    line
                                )
                            )

                            cid = int(
                                item[
                                    "canonical_match_id"
                                ]
                            )

                            if (
                                cid
                                in collision_ids
                            ):
                                continue

                            if (
                                cid
                                in claimed_canonical
                            ):
                                continue

                            eid = str(
                                item[
                                    "external_match_id"
                                ]
                            )

                            if (
                                eid
                                in accepted_external
                            ):
                                continue

                            accepted_out.write(
                                json.dumps(
                                    item,
                                    ensure_ascii=False,
                                    separators=(
                                        ",",
                                        ":",
                                    ),
                                )
                                + "\n"
                            )

                            gain += 1
                            if item.get("team_pair_verified"):
                                strict_team_pair_gain += 1

                            claimed_canonical.add(
                                cid
                            )

                            accepted_external.add(
                                eid
                            )

                            home_id = str(
                                item[
                                    "external_home_team_id"
                                ]
                                or ""
                            )

                            away_id = str(
                                item[
                                    "external_away_team_id"
                                ]
                                or ""
                            )

                            league_id = str(
                                item[
                                    "external_tournament_id"
                                ]
                                or ""
                            )

                            if home_id:
                                team_targets[
                                    home_id
                                ].add(
                                    item[
                                        "canonical_home_team_id"
                                    ]
                                )

                            if away_id:
                                team_targets[
                                    away_id
                                ].add(
                                    item[
                                        "canonical_away_team_id"
                                    ]
                                )

                            if league_id:
                                league_targets[
                                    league_id
                                ].add(
                                    item[
                                        "canonical_tournament_id"
                                    ]
                                )

                            safe_new_by_league[
                                league_id
                            ] += 1

            meta = {
                "pass": pass_no,
                "proposed": (
                    proposed_total
                ),
                "gain": gain,
                "verified_team_pair_gain": strict_team_pair_gain,
                "collision_canonical_ids": (
                    len(
                        collision_ids
                    )
                ),
                "team_map_after": len(
                    unique_map(
                        team_targets
                    )
                ),
                "league_map_after": len(
                    unique_map(
                        league_targets
                    )
                ),
            }

            complete_path.write_text(
                json.dumps(
                    meta,
                    indent=2,
                ),
                encoding="utf-8",
            )

            completed_passes.append(
                meta
            )

            print()
            print(
                f"PASS {pass_no:02} COMPLETE"
            )

            print(
                "proposed:",
                proposed_total,
            )

            print(
                "accepted:",
                gain,
                "verified_team_pairs:",
                strict_team_pair_gain,
            )

            print(
                "collision canonical IDs:",
                len(
                    collision_ids
                ),
            )

            print(
                "team map:",
                meta[
                    "team_map_after"
                ],
            )

            print(
                "league map:",
                meta[
                    "league_map_after"
                ],
            )

            if gain == 0:
                break

        # ============================================================
        # FINAL SUMMARY
        # ============================================================

        new_safe = sum(
            x["gain"]
            for x in completed_passes
        )

        print()
        print(
            "=" * 120
        )
        print(
            "BSD GLOBAL IDENTITY v3 — FINAL AUDIT"
        )
        print(
            "=" * 120
        )

        print(
            "catalog matches:",
            current_catalog_count,
        )

        print(
            "existing SAFE:",
            existing_safe_count,
        )

        print(
            "new SAFE:",
            new_safe,
        )
        print(
            "new VERIFIED TEAM PAIR MATCHES:",
            sum(x.get("verified_team_pair_gain", 0)
                for x in completed_passes),
        )

        print(
            "prospective TOTAL SAFE:",
            existing_safe_count
            + new_safe,
        )

        print(
            "still unresolved:",
            current_catalog_count
            - existing_safe_count
            - new_safe,
        )

        print(
            "unique team mappings:",
            len(
                unique_map(
                    team_targets
                )
            ),
        )

        print(
            "unique league mappings:",
            len(
                unique_map(
                    league_targets
                )
            ),
        )

        print()
        print(
            "PASSES"
        )

        for meta in (
            completed_passes
        ):
            print(
                f"pass "
                f"{meta['pass']:02} "
                f"proposed="
                f"{meta['proposed']:7} "
                f"accepted="
                f"{meta['gain']:7} "
                f"collisions="
                f"{meta['collision_canonical_ids']:5}"
            )

        print()
        print(
            "TOP LEAGUES BY NEW SAFE"
        )

        league_names = {
            str(row["external_id"]): (
                row["external_name"]
                or ""
            )
            for row in (
                ProviderEntityLink.objects
                .filter(
                    provider=provider,
                    entity_type=(
                        "tournament"
                    ),
                )
                .values(
                    "external_id",
                    "external_name",
                )
            )
        }

        for (
            league_id,
            n,
        ) in safe_new_by_league.most_common(
            40
        ):
            print(
                f"{league_id:>6} "
                f"{league_names.get(league_id, '')[:36]:36} "
                f"{n:7}"
            )

        print()
        print(
            "STATE DIR:",
            state_dir,
        )

        print(
            "READ ONLY — "
            "NO ProviderMatchLink WRITES"
        )
