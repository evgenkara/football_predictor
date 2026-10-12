from __future__ import annotations

import gzip
import hashlib
import json
import math
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean

from football.models import Match


EXPERIMENT = "match_context_foundation_v1"
SCHEMA_VERSION = 1

RESULT_EMBARGO = timedelta(hours=6)

FREEZE_ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "candidate_matrix_v2_training_freeze_v1"
)

FEATURE_PATH = (
    FREEZE_ROOT
    / "features.jsonl.gz"
)

FREEZE_MANIFEST = (
    FREEZE_ROOT
    / "freeze.json"
)

ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "match_context_foundation_v1"
)

OUTPUT = (
    ROOT
    / "context.jsonl.gz"
)

REPORT_JSON = (
    ROOT
    / "report.json"
)

REPORT_TXT = (
    ROOT
    / "report.txt"
)


# Fixed engineering constants.
# They are NOT tuned against OOF results.
ELO_INITIAL = 1500.0
ELO_K = 20.0
ELO_HOME_ADVANTAGE = 65.0


EXCLUDED_STATUS_PARTS = (
    "cancel",
    "postpon",
    "abandon",
    "suspend",
    "interrupt",
)


# ============================================================
# IO
# ============================================================


def parse_dt(value):
    if isinstance(
        value,
        datetime,
    ):
        return value

    return datetime.fromisoformat(
        str(value).replace(
            "Z",
            "+00:00",
        )
    )


def sha256(path):
    h = hashlib.sha256()

    with open(path, "rb") as f:
        while True:
            chunk = f.read(
                1024 * 1024
            )

            if not chunk:
                break

            h.update(chunk)

    return h.hexdigest()


def read_jsonl_gz(path):
    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as f:
        return [
            json.loads(line)
            for line in f
            if line.strip()
        ]


def write_jsonl_gz(
    path,
    rows,
):
    tmp = Path(
        str(path) + ".tmp"
    )

    with gzip.open(
        tmp,
        "wt",
        encoding="utf-8",
    ) as f:
        for row in rows:
            f.write(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(
                        ",",
                        ":",
                    ),
                )
                + "\n"
            )

    tmp.replace(path)


def verify_freeze():
    manifest = json.loads(
        FREEZE_MANIFEST.read_text(
            encoding="utf-8"
        )
    )

    expected = (
        manifest[
            "files"
        ][
            "features.jsonl.gz"
        ][
            "sha256"
        ]
    )

    actual = sha256(
        FEATURE_PATH
    )

    if actual != expected:
        raise RuntimeError(
            "Candidate Matrix freeze changed: "
            f"{expected} != {actual}"
        )

    return manifest


# ============================================================
# STATE
# ============================================================


class TeamState:
    def __init__(self):
        self.overall = deque(
            maxlen=10
        )

        self.home = deque(
            maxlen=10
        )

        self.away = deque(
            maxlen=10
        )

        # More history than we need for
        # congestion calculations.
        self.recent_dates = deque(
            maxlen=100
        )


class CompetitionState:
    def __init__(self):
        self.matches = deque(
            maxlen=200
        )


team_state = defaultdict(
    TeamState
)

tournament_state = defaultdict(
    CompetitionState
)

season_state = defaultdict(
    CompetitionState
)

elo = defaultdict(
    lambda: ELO_INITIAL
)


# ============================================================
# MATCH UPDATE
# ============================================================


def usable_history_match(
    row,
):
    if (
        row["home_score"] is None
        or row["away_score"] is None
    ):
        return False

    status = str(
        row.get(
            "status"
        )
        or ""
    ).lower()

    if any(
        token in status
        for token
        in EXCLUDED_STATUS_PARTS
    ):
        return False

    return True


def points(
    gf,
    ga,
):
    if gf > ga:
        return 3.0

    if gf == ga:
        return 1.0

    return 0.0


def match_record(
    *,
    kickoff,
    gf,
    ga,
):
    total = gf + ga

    return {
        "kickoff":
            kickoff,

        "gf":
            float(gf),

        "ga":
            float(ga),

        "gd":
            float(
                gf - ga
            ),

        "points":
            points(
                gf,
                ga,
            ),

        "win":
            float(
                gf > ga
            ),

        "draw":
            float(
                gf == ga
            ),

        "loss":
            float(
                gf < ga
            ),

        "over25":
            float(
                total > 2.5
            ),

        "btts":
            float(
                gf > 0
                and ga > 0
            ),

        "total_goals":
            float(total),
    }


def elo_expected_home(
    home_rating,
    away_rating,
):
    adjusted_home = (
        home_rating
        + ELO_HOME_ADVANTAGE
    )

    return 1.0 / (
        1.0
        + 10.0
        ** (
            (
                away_rating
                - adjusted_home
            )
            / 400.0
        )
    )


def apply_history_match(
    row,
):
    kickoff = row[
        "start_timestamp"
    ]

    home_id = int(
        row[
            "home_team_id"
        ]
    )

    away_id = int(
        row[
            "away_team_id"
        ]
    )

    tournament_id = int(
        row[
            "tournament_id"
        ]
    )

    season_id = int(
        row[
            "season_id"
        ]
    )

    hg = int(
        row[
            "home_score"
        ]
    )

    ag = int(
        row[
            "away_score"
        ]
    )

    home_record = match_record(
        kickoff=kickoff,
        gf=hg,
        ga=ag,
    )

    away_record = match_record(
        kickoff=kickoff,
        gf=ag,
        ga=hg,
    )

    hs = team_state[
        home_id
    ]

    as_ = team_state[
        away_id
    ]

    hs.overall.append(
        home_record
    )

    hs.home.append(
        home_record
    )

    hs.recent_dates.append(
        kickoff
    )

    as_.overall.append(
        away_record
    )

    as_.away.append(
        away_record
    )

    as_.recent_dates.append(
        kickoff
    )

    competition_record = {
        "kickoff":
            kickoff,

        "home_win":
            float(
                hg > ag
            ),

        "draw":
            float(
                hg == ag
            ),

        "away_win":
            float(
                hg < ag
            ),

        "goals":
            float(
                hg + ag
            ),

        "over25":
            float(
                hg + ag > 2.5
            ),

        "btts":
            float(
                hg > 0
                and ag > 0
            ),
    }

    tournament_state[
        tournament_id
    ].matches.append(
        competition_record
    )

    season_state[
        (
            tournament_id,
            season_id,
        )
    ].matches.append(
        competition_record
    )

    # Elo update happens only after the
    # historical match becomes admissible.
    rh = elo[
        home_id
    ]

    ra = elo[
        away_id
    ]

    expected_home = (
        elo_expected_home(
            rh,
            ra,
        )
    )

    if hg > ag:
        actual_home = 1.0

    elif hg == ag:
        actual_home = 0.5

    else:
        actual_home = 0.0

    delta = (
        ELO_K
        * (
            actual_home
            - expected_home
        )
    )

    elo[
        home_id
    ] = rh + delta

    elo[
        away_id
    ] = ra - delta


# ============================================================
# ROLLING FEATURES
# ============================================================


def window(
    records,
    n,
):
    return list(
        records
    )[
        -n:
    ]


def avg(
    records,
    key,
):
    if not records:
        return None

    return mean(
        float(
            row[key]
        )
        for row in records
    )


def team_window_features(
    records,
    prefix,
):
    result = {}

    for n in (
        5,
        10,
    ):
        rows = window(
            records,
            n,
        )

        result[
            f"{prefix}_n{n}"
        ] = len(rows)

        for key in (
            "points",
            "gf",
            "ga",
            "gd",
            "win",
            "draw",
            "over25",
            "btts",
            "total_goals",
        ):
            result[
                f"{prefix}_{key}_{n}"
            ] = avg(
                rows,
                key,
            )

    return result


def congestion_features(
    state,
    *,
    kickoff,
    prefix,
):
    dates = list(
        state.recent_dates
    )

    previous = (
        dates[-1]
        if dates
        else None
    )

    return {
        f"{prefix}_rest_days":
            (
                (
                    kickoff
                    - previous
                ).total_seconds()
                / 86400.0
                if previous
                else None
            ),

        f"{prefix}_matches_7d":
            sum(
                1
                for date in dates
                if timedelta(0)
                < (
                    kickoff - date
                )
                <= timedelta(
                    days=7
                )
            ),

        f"{prefix}_matches_14d":
            sum(
                1
                for date in dates
                if timedelta(0)
                < (
                    kickoff - date
                )
                <= timedelta(
                    days=14
                )
            ),
    }


def competition_features(
    records,
    *,
    prefix,
):
    result = {}

    for n in (
        50,
        200,
    ):
        rows = list(
            records
        )[
            -n:
        ]

        result[
            f"{prefix}_n{n}"
        ] = len(rows)

        for key in (
            "home_win",
            "draw",
            "away_win",
            "goals",
            "over25",
            "btts",
        ):
            result[
                f"{prefix}_{key}_{n}"
            ] = avg(
                rows,
                key,
            )

    return result


def season_features(
    records,
):
    rows = list(
        records
    )

    return {
        "season_matches_n":
            len(rows),

        "season_home_win_rate":
            avg(
                rows,
                "home_win",
            ),

        "season_draw_rate":
            avg(
                rows,
                "draw",
            ),

        "season_away_win_rate":
            avg(
                rows,
                "away_win",
            ),

        "season_goals_per_match":
            avg(
                rows,
                "goals",
            ),

        "season_over25_rate":
            avg(
                rows,
                "over25",
            ),

        "season_btts_rate":
            avg(
                rows,
                "btts",
            ),
    }


# ============================================================
# TARGET CONTEXT
# ============================================================


def safe_diff(
    left,
    right,
):
    if (
        left is None
        or right is None
    ):
        return None

    return float(left) - float(
        right
    )


def safe_mean(
    values,
):
    values = [
        float(value)
        for value in values
        if value is not None
    ]

    if not values:
        return None

    return mean(values)


def build_target_context(
    target,
):
    match_id = int(
        target[
            "match_id"
        ]
    )

    kickoff = target[
        "start_timestamp"
    ]

    decision_asof = target[
        "decision_asof"
    ]

    cutoff = (
        decision_asof
        - RESULT_EMBARGO
    )

    home_id = int(
        target[
            "home_team_id"
        ]
    )

    away_id = int(
        target[
            "away_team_id"
        ]
    )

    tournament_id = int(
        target[
            "tournament_id"
        ]
    )

    season_id = int(
        target[
            "season_id"
        ]
    )

    hs = team_state[
        home_id
    ]

    as_ = team_state[
        away_id
    ]

    home_overall = (
        team_window_features(
            hs.overall,
            "home",
        )
    )

    away_overall = (
        team_window_features(
            as_.overall,
            "away",
        )
    )

    home_venue = (
        team_window_features(
            hs.home,
            "home_home",
        )
    )

    away_venue = (
        team_window_features(
            as_.away,
            "away_away",
        )
    )

    schedule = {
        **congestion_features(
            hs,
            kickoff=kickoff,
            prefix="home",
        ),

        **congestion_features(
            as_,
            kickoff=kickoff,
            prefix="away",
        ),
    }

    tournament = (
        competition_features(
            tournament_state[
                tournament_id
            ].matches,
            prefix="tournament",
        )
    )

    season = season_features(
        season_state[
            (
                tournament_id,
                season_id,
            )
        ].matches
    )

    home_elo = float(
        elo[
            home_id
        ]
    )

    away_elo = float(
        elo[
            away_id
        ]
    )

    matchup = {
        "elo_home":
            home_elo,

        "elo_away":
            away_elo,

        "elo_diff":
            home_elo
            - away_elo,

        "elo_expected_home":
            elo_expected_home(
                home_elo,
                away_elo,
            ),

        "ppg10_diff":
            safe_diff(
                home_overall[
                    "home_points_10"
                ],
                away_overall[
                    "away_points_10"
                ],
            ),

        "venue_ppg10_diff":
            safe_diff(
                home_venue[
                    "home_home_points_10"
                ],
                away_venue[
                    "away_away_points_10"
                ],
            ),

        "goal_diff10_gap":
            safe_diff(
                home_overall[
                    "home_gd_10"
                ],
                away_overall[
                    "away_gd_10"
                ],
            ),

        "home_attack_vs_away_defence":
            safe_diff(
                home_overall[
                    "home_gf_10"
                ],
                away_overall[
                    "away_ga_10"
                ],
            ),

        "away_attack_vs_home_defence":
            safe_diff(
                away_overall[
                    "away_gf_10"
                ],
                home_overall[
                    "home_ga_10"
                ],
            ),

        "recent_total_goals_proxy":
            safe_mean(
                [
                    home_overall[
                        "home_gf_10"
                    ],
                    home_overall[
                        "home_ga_10"
                    ],
                    away_overall[
                        "away_gf_10"
                    ],
                    away_overall[
                        "away_ga_10"
                    ],
                ]
            ),

        "recent_over25_propensity":
            safe_mean(
                [
                    home_overall[
                        "home_over25_10"
                    ],
                    away_overall[
                        "away_over25_10"
                    ],
                ]
            ),

        "recent_btts_propensity":
            safe_mean(
                [
                    home_overall[
                        "home_btts_10"
                    ],
                    away_overall[
                        "away_btts_10"
                    ],
                ]
            ),

        "recent_draw_propensity":
            safe_mean(
                [
                    home_overall[
                        "home_draw_10"
                    ],
                    away_overall[
                        "away_draw_10"
                    ],
                ]
            ),

        "rest_days_diff":
            safe_diff(
                schedule[
                    "home_rest_days"
                ],
                schedule[
                    "away_rest_days"
                ],
            ),

        "matches_7d_diff":
            safe_diff(
                schedule[
                    "home_matches_7d"
                ],
                schedule[
                    "away_matches_7d"
                ],
            ),

        "matches_14d_diff":
            safe_diff(
                schedule[
                    "home_matches_14d"
                ],
                schedule[
                    "away_matches_14d"
                ],
            ),
    }

    quality = {
        "home_history_5":
            len(
                hs.overall
            ) >= 5,

        "away_history_5":
            len(
                as_.overall
            ) >= 5,

        "home_history_10":
            len(
                hs.overall
            ) >= 10,

        "away_history_10":
            len(
                as_.overall
            ) >= 10,

        "home_venue_history_5":
            len(
                hs.home
            ) >= 5,

        "away_venue_history_5":
            len(
                as_.away
            ) >= 5,

        "tournament_history_50":
            len(
                tournament_state[
                    tournament_id
                ].matches
            ) >= 50,

        "season_history_20":
            len(
                season_state[
                    (
                        tournament_id,
                        season_id,
                    )
                ].matches
            ) >= 20,
    }

    return {
        "schema_version":
            SCHEMA_VERSION,

        "experiment":
            EXPERIMENT,

        "match_id":
            match_id,

        "kickoff":
            kickoff.isoformat(),

        "decision_asof":
            decision_asof.isoformat(),

        "history_cutoff":
            cutoff.isoformat(),

        "history_embargo_hours":
            6.0,

        "identity": {
            "home_team_id":
                home_id,

            "away_team_id":
                away_id,

            "tournament_id":
                tournament_id,

            "season_id":
                season_id,
        },

        "team": {
            **home_overall,
            **away_overall,
            **home_venue,
            **away_venue,
        },

        "schedule":
            schedule,

        "competition": {
            **tournament,
            **season,
        },

        "matchup":
            matchup,

        "quality":
            quality,
    }


# ============================================================
# REPORT HELPERS
# ============================================================


def numeric_leaves(
    value,
    prefix="",
):
    if isinstance(
        value,
        dict,
    ):
        for key, child in (
            value.items()
        ):
            name = (
                f"{prefix}.{key}"
                if prefix
                else str(key)
            )

            yield from numeric_leaves(
                child,
                name,
            )

    elif isinstance(
        value,
        bool,
    ):
        yield (
            prefix,
            float(value),
        )

    elif isinstance(
        value,
        (
            int,
            float,
        ),
    ):
        if math.isfinite(
            float(value)
        ):
            yield (
                prefix,
                float(value),
            )


# ============================================================
# RUN
# ============================================================


def run():
    # run() must be reproducible even when invoked more than
    # once inside the same Python process.
    team_state.clear()
    tournament_state.clear()
    season_state.clear()
    elo.clear()

    manifest = verify_freeze()

    frozen = read_jsonl_gz(
        FEATURE_PATH
    )

    target_ids = [
        int(
            row[
                "match_id"
            ]
        )
        for row in frozen
    ]

    frozen_by_match = {
        int(
            row[
                "match_id"
            ]
        ):
            row
        for row in frozen
    }

    db_targets = {
        int(row["id"]):
            row
        for row in (
            Match.objects
            .filter(
                id__in=target_ids
            )
            .values(
                "id",
                "home_team_id",
                "away_team_id",
                "tournament_id",
                "season_id",
                "start_timestamp",
            )
        )
    }

    if len(
        db_targets
    ) != len(
        target_ids
    ):
        missing = (
            set(
                target_ids
            )
            - set(
                db_targets
            )
        )

        raise RuntimeError(
            "Frozen matches missing from DB: "
            f"{sorted(missing)[:20]}"
        )

    targets = []
    kickoff_lineage_mismatches = []

    for match_id in target_ids:
        frozen_row = (
            frozen_by_match[
                match_id
            ]
        )

        db = db_targets[
            match_id
        ]

        kickoff = db[
            "start_timestamp"
        ]

        frozen_kickoff = parse_dt(
            frozen_row[
                "kickoff"
            ]
        )

        if kickoff != frozen_kickoff:
            drift_minutes = (
                kickoff
                - frozen_kickoff
            ).total_seconds() / 60.0

            kickoff_lineage_mismatches.append(
                {
                    "match_id":
                        match_id,

                    "frozen_kickoff":
                        frozen_kickoff.isoformat(),

                    "db_kickoff":
                        kickoff.isoformat(),

                    "drift_minutes":
                        drift_minutes,
                }
            )

        decision = parse_dt(
            frozen_row[
                "decision_asof"
            ]
        )

        if decision >= kickoff:
            raise RuntimeError(
                "Invalid target decision time: "
                f"{match_id}"
            )

        targets.append(
            {
                "match_id":
                    match_id,

                "decision_asof":
                    decision,

                **db,

                # Historical training lineage is immutable:
                # never replace the frozen decision-time
                # schedule with today's mutable DB schedule.
                "start_timestamp":
                    frozen_kickoff,

                # Audit only. Never used for feature timing.
                "db_start_timestamp":
                    kickoff,
            }
        )

    targets.sort(
        key=lambda row: (
            row[
                "decision_asof"
            ]
            - RESULT_EMBARGO,
            row[
                "match_id"
            ],
        )
    )

    max_cutoff = max(
        row[
            "decision_asof"
        ]
        - RESULT_EMBARGO
        for row in targets
    )

    history_qs = (
        Match.objects
        .filter(
            start_timestamp__lte=
                max_cutoff,

            home_score__isnull=False,
            away_score__isnull=False,
        )
        # Strong leakage guard:
        # frozen target matches are never admissible history,
        # even if their live DB kickoff was later edited.
        .exclude(
            id__in=target_ids
        )
        .values(
            "id",
            "start_timestamp",
            "status",
            "home_team_id",
            "away_team_id",
            "tournament_id",
            "season_id",
            "home_score",
            "away_score",
        )
        .order_by(
            "start_timestamp",
            "id",
        )
    )

    history_iter = (
        history_qs.iterator(
            chunk_size=50000
        )
    )

    current = next(
        history_iter,
        None,
    )

    processed = 0
    excluded = 0

    output = []

    for target in targets:
        cutoff = (
            target[
                "decision_asof"
            ]
            - RESULT_EMBARGO
        )

        while (
            current is not None
            and current[
                "start_timestamp"
            ] <= cutoff
        ):
            if usable_history_match(
                current
            ):
                apply_history_match(
                    current
                )

                processed += 1

            else:
                excluded += 1

            current = next(
                history_iter,
                None,
            )

        row = build_target_context(
            target
        )

        output.append(
            row
        )

    output.sort(
        key=lambda row: (
            row[
                "kickoff"
            ],
            int(
                row[
                    "match_id"
                ]
            ),
        )
    )

    if len(output) != len(frozen):
        raise RuntimeError(
            "Context population mismatch"
        )

    # --------------------------------------------------------
    # Coverage report
    # --------------------------------------------------------

    coverage = Counter()
    values = defaultdict(
        list
    )

    for row in output:
        for key, value in numeric_leaves(
            {
                "team":
                    row[
                        "team"
                    ],

                "schedule":
                    row[
                        "schedule"
                    ],

                "competition":
                    row[
                        "competition"
                    ],

                "matchup":
                    row[
                        "matchup"
                    ],
            }
        ):
            coverage[
                key
            ] += 1

            values[
                key
            ].append(
                value
            )

    quality = Counter()

    for row in output:
        for key, value in (
            row[
                "quality"
            ].items()
        ):
            if value:
                quality[
                    key
                ] += 1

    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    write_jsonl_gz(
        OUTPUT,
        output,
    )

    report = {
        "schema_version":
            SCHEMA_VERSION,

        "experiment":
            EXPERIMENT,

        "population": {
            "input_matches":
                len(frozen),

            "output_matches":
                len(output),

            "preserved":
                len(frozen)
                == len(output),
        },

        "history": {
            "result_embargo_hours":
                6.0,

            "history_rule":
                (
                    "start_timestamp <= "
                    "decision_asof - 6h"
                ),

            "target_matches_excluded":
                True,

            "matches_processed":
                processed,

            "matches_excluded":
                excluded,

            "max_history_cutoff":
                max_cutoff.isoformat(),
        },

        "kickoff_lineage": {
            "policy":
                "FROZEN_KICKOFF_WINS",

            "mismatches":
                len(
                    kickoff_lineage_mismatches
                ),

            "max_abs_drift_minutes":
                (
                    max(
                        abs(
                            row[
                                "drift_minutes"
                            ]
                        )
                        for row
                        in kickoff_lineage_mismatches
                    )
                    if kickoff_lineage_mismatches
                    else 0.0
                ),

            "examples":
                kickoff_lineage_mismatches[
                    :20
                ],
        },

        "elo": {
            "initial":
                ELO_INITIAL,

            "k":
                ELO_K,

            "home_advantage":
                ELO_HOME_ADVANTAGE,

            "tuned":
                False,
        },

        "quality_coverage": {
            key: {
                "n":
                    count,

                "rate":
                    count
                    / len(output),
            }
            for key, count
            in sorted(
                quality.items()
            )
        },

        "feature_coverage": {
            key: {
                "n":
                    count,

                "rate":
                    count
                    / len(output),
            }
            for key, count
            in sorted(
                coverage.items()
            )
        },

        "input_freeze": {
            "frozen_at":
                manifest[
                    "frozen_at"
                ],

            "features_sha256":
                manifest[
                    "files"
                ][
                    "features.jsonl.gz"
                ][
                    "sha256"
                ],
        },

        "output": {
            "path":
                str(OUTPUT),

            "sha256":
                None,
        },

        "integrity": {
            "population_preserved":
                True,

            "post_decision_results":
                0,

            "target_results_used":
                False,

            "target_ids_excluded_from_history":
                True,

            "frozen_kickoff_used":
                True,

            "status":
                "PASS",
        },
    }

    report[
        "output"
    ][
        "sha256"
    ] = sha256(
        OUTPUT
    )

    REPORT_JSON.write_text(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    lines = [
        (
            "MAGICSCORE "
            "MATCH CONTEXT FOUNDATION v1"
        ),
        "=" * 96,
        "",
        "CAUSAL RESULT-BASED CONTEXT",
        (
            "history cutoff = "
            "decision_asof - 6h"
        ),
        (
            "standings/statistics are NOT "
            "used in v1"
        ),
        "",
        "POPULATION",
        (
            f"Input matches:  "
            f"{len(frozen)}"
        ),
        (
            f"Output matches: "
            f"{len(output)}"
        ),
        "Population preserved: YES",
        "",
        "KICKOFF LINEAGE",
        (
            "Frozen-vs-DB mismatches: "
            f"{len(kickoff_lineage_mismatches)}"
        ),
        (
            "Max absolute drift: "
            + (
                f"{max(abs(row['drift_minutes']) for row in kickoff_lineage_mismatches):.1f} min"
                if kickoff_lineage_mismatches
                else "0.0 min"
            )
        ),
        "Policy: FROZEN_KICKOFF_WINS",
        "",
        "HISTORY",
        (
            "Historical matches processed: "
            f"{processed}"
        ),
        (
            "Historical matches excluded:  "
            f"{excluded}"
        ),
        "",
        "ELO",
        (
            f"Initial={ELO_INITIAL:.0f} "
            f"K={ELO_K:.0f} "
            f"home_adv={ELO_HOME_ADVANTAGE:.0f}"
        ),
        "Parameters tuned: NO",
        "",
        "QUALITY COVERAGE",
    ]

    for key, item in sorted(
        report[
            "quality_coverage"
        ].items()
    ):
        lines.append(
            f"{key:<30} "
            f"{item['n']:>4}/"
            f"{len(output)} "
            f"{item['rate']:7.2%}"
        )

    lines.extend(
        [
            "",
            "KEY FEATURE COVERAGE",
        ]
    )

    key_features = (
        "matchup.elo_diff",
        "matchup.ppg10_diff",
        "matchup.venue_ppg10_diff",
        "matchup.goal_diff10_gap",
        "matchup.home_attack_vs_away_defence",
        "matchup.away_attack_vs_home_defence",
        "matchup.recent_total_goals_proxy",
        "matchup.recent_over25_propensity",
        "matchup.recent_btts_propensity",
        "matchup.recent_draw_propensity",
        "schedule.home_rest_days",
        "schedule.away_rest_days",
        "competition.tournament_draw_50",
        "competition.tournament_goals_50",
        "competition.season_draw_rate",
    )

    for key in key_features:
        item = (
            report[
                "feature_coverage"
            ].get(
                key,
                {
                    "n": 0,
                    "rate": 0.0,
                },
            )
        )

        lines.append(
            f"{key:<48} "
            f"{item['n']:>4}/"
            f"{len(output)} "
            f"{item['rate']:7.2%}"
        )

    lines.extend(
        [
            "",
            "INTEGRITY",
            "post_decision_results:          0",
            "target_results_used:             NO",
            "target_ids_excluded_from_history: YES",
            "frozen_kickoff_used:             YES",
            "STATUS: PASS",
            "",
            "OUTPUT SHA256",
            report[
                "output"
            ][
                "sha256"
            ],
        ]
    )

    REPORT_TXT.write_text(
        "\n".join(
            lines
        )
        + "\n",
        encoding="utf-8",
    )

    return report
