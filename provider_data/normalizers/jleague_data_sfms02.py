from __future__ import annotations

import re
from collections import defaultdict
from html.parser import HTMLParser


NORMALIZATION_VERSION = "jleague_data_sfms02_v1"

POSITIONS = {
    "GK",
    "DF",
    "MF",
    "FW",
}

TARGET_SECTIONS = {
    "先発",
    "控え",
    "交代",
    "警告",
    "退場",
    "退場者",
}

MINUTE_RE = re.compile(
    r"^\s*(\d+)'(?:\+(\d+))?\s*$"
)


# =============================================================================
# HTML STRUCTURE
# =============================================================================


class SFMS02Parser(HTMLParser):
    def __init__(self):
        super().__init__()

        self.skip_depth = 0

        self.tokens = []

        self.heading_tag = None
        self.heading_buf = []
        self.section = ""

        self.current_table = None
        self.tables = []

        self.current_row = None
        self.current_cell = None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()

        if tag in {
            "script",
            "style",
        }:
            self.skip_depth += 1
            return

        if self.skip_depth:
            return

        if tag in {
            "h3",
            "h4",
        }:
            self.heading_tag = tag
            self.heading_buf = []

        elif tag == "table":
            self.current_table = {
                "section": self.section,
                "rows": [],
            }

        elif (
            tag == "tr"
            and self.current_table is not None
        ):
            self.current_row = []

        elif (
            tag in {
                "td",
                "th",
            }
            and self.current_row is not None
        ):
            self.current_cell = []

    def handle_data(self, data):
        if self.skip_depth:
            return

        text = " ".join(
            data.split()
        )

        if not text:
            return

        self.tokens.append(
            text
        )

        if self.heading_tag:
            self.heading_buf.append(
                text
            )

        if self.current_cell is not None:
            self.current_cell.append(
                text
            )

    def handle_endtag(self, tag):
        tag = tag.lower()

        if tag in {
            "script",
            "style",
        }:
            if self.skip_depth:
                self.skip_depth -= 1
            return

        if self.skip_depth:
            return

        if (
            self.heading_tag
            and tag == self.heading_tag
        ):
            heading = " ".join(
                self.heading_buf
            ).strip()

            if (
                self.heading_tag == "h4"
                and heading
            ):
                self.section = heading

            self.heading_tag = None
            self.heading_buf = []

        elif (
            tag in {
                "td",
                "th",
            }
            and self.current_cell is not None
        ):
            self.current_row.append(
                " ".join(
                    self.current_cell
                ).strip()
            )

            self.current_cell = None

        elif (
            tag == "tr"
            and self.current_row is not None
        ):
            if self.current_row:
                self.current_table[
                    "rows"
                ].append(
                    self.current_row
                )

            self.current_row = None

        elif (
            tag == "table"
            and self.current_table is not None
        ):
            self.tables.append(
                self.current_table
            )

            self.current_table = None


# =============================================================================
# BASIC HELPERS
# =============================================================================


def _player_rows(table):
    rows = []

    for row in table["rows"]:
        if (
            len(row) >= 3
            and row[0] in POSITIONS
        ):
            rows.append(
                row
            )

    return rows


def _section_tables(parsed, section):
    return [
        table
        for table in parsed.tables
        if table["section"] == section
    ]


def _player_tables(parsed, section):
    result = []

    for table in _section_tables(
        parsed,
        section,
    ):
        rows = _player_rows(
            table
        )

        if rows:
            result.append(
                rows
            )

    return result


def _parse_player_row(
    row,
    *,
    side,
    starter,
    row_index,
):
    return {
        "side": side,
        "starter": starter,
        "position": (
            row[0]
            if len(row) > 0
            else ""
        ),
        "shirt_number": (
            row[1]
            if len(row) > 1
            else ""
        ),
        "name": (
            row[2]
            if len(row) > 2
            else ""
        ),
        "row_index": row_index,
    }


def _parse_minute(value):
    value = (
        value
        or ""
    ).strip()

    match = MINUTE_RE.match(
        value
    )

    if not match:
        return {
            "raw": value,
            "minute": None,
            "stoppage": None,
            "minute_total": None,
        }

    minute = int(
        match.group(1)
    )

    stoppage = (
        int(match.group(2))
        if match.group(2)
        else 0
    )

    return {
        "raw": value,
        "minute": minute,
        "stoppage": stoppage,
        "minute_total": (
            minute + stoppage
        ),
    }


def _number(value):
    value = (
        str(value)
        .replace(",", "")
        .replace("%", "")
        .strip()
    )

    try:
        result = float(
            value
        )
    except Exception:
        return None

    if result.is_integer():
        return int(
            result
        )

    return result


def _neighboring_stat(
    tokens,
    label,
):
    for index, token in enumerate(
        tokens
    ):
        if token != label:
            continue

        home = None
        away = None

        for i in range(
            index - 1,
            max(
                -1,
                index - 8,
            ),
            -1,
        ):
            value = _number(
                tokens[i]
            )

            if value is not None:
                home = value
                break

        for i in range(
            index + 1,
            min(
                len(tokens),
                index + 8,
            ),
        ):
            value = _number(
                tokens[i]
            )

            if value is not None:
                away = value
                break

        if (
            home is not None
            and away is not None
        ):
            return (
                home,
                away,
            )

    return None


# =============================================================================
# SIDE RESOLUTION
# =============================================================================


def _squad_name_sets(players):
    result = {
        "home": set(),
        "away": set(),
    }

    for player in players:
        result[
            player["side"]
        ].add(
            player["name"]
        )

    return result


def _infer_side(
    names,
    squad_names,
    expected=None,
):
    names = [
        name
        for name in names
        if name
    ]

    candidates = []

    for side in (
        "home",
        "away",
    ):
        if all(
            name
            in squad_names[side]
            for name in names
        ):
            candidates.append(
                side
            )

    if (
        expected
        and expected in candidates
    ):
        return expected

    if len(candidates) == 1:
        return candidates[0]

    return None


# =============================================================================
# LINEUPS
# =============================================================================


def _parse_lineups(parsed):
    starter_tables = (
        _player_tables(
            parsed,
            "先発",
        )
    )

    bench_tables = (
        _player_tables(
            parsed,
            "控え",
        )
    )

    if len(starter_tables) != 2:
        raise ValueError(
            "Expected exactly two starter "
            f"tables, got {len(starter_tables)}"
        )

    if len(bench_tables) != 2:
        raise ValueError(
            "Expected exactly two bench "
            f"tables, got {len(bench_tables)}"
        )

    if [
        len(x)
        for x in starter_tables
    ] != [11, 11]:
        raise ValueError(
            "Starter table counts are not "
            f"11/11: "
            f"{[len(x) for x in starter_tables]}"
        )

    players = []

    row_index = 1

    for side, table in zip(
        (
            "home",
            "away",
        ),
        starter_tables,
    ):
        for row in table:
            players.append(
                _parse_player_row(
                    row,
                    side=side,
                    starter=True,
                    row_index=(
                        row_index
                    ),
                )
            )

            row_index += 1

    for side, table in zip(
        (
            "home",
            "away",
        ),
        bench_tables,
    ):
        for row in table:
            players.append(
                _parse_player_row(
                    row,
                    side=side,
                    starter=False,
                    row_index=(
                        row_index
                    ),
                )
            )

            row_index += 1

    return players


# =============================================================================
# SUBSTITUTIONS
# =============================================================================


def _event_rows(table):
    return [
        row
        for row in table["rows"]
        if any(
            cell in {
                "▽",
                "▲",
            }
            for cell in row
        )
    ]


def _parse_substitutions(
    parsed,
    squad_names,
):
    tables = [
        table
        for table in _section_tables(
            parsed,
            "交代",
        )
        if _event_rows(
            table
        )
    ]

    events = []
    unresolved = []

    for table_index, table in enumerate(
        tables
    ):
        rows = _event_rows(
            table
        )

        expected_side = None

        if len(tables) == 2:
            expected_side = (
                "home"
                if table_index == 0
                else "away"
            )

        if len(rows) % 2:
            unresolved.append({
                "reason": (
                    "odd_substitution_"
                    "row_count"
                ),
                "table_index": (
                    table_index
                ),
                "rows": rows,
            })

            continue

        for i in range(
            0,
            len(rows),
            2,
        ):
            out_row = rows[i]
            in_row = rows[
                i + 1
            ]

            out_symbol = next(
                (
                    x
                    for x in out_row
                    if x in {
                        "▽",
                        "▲",
                    }
                ),
                "",
            )

            in_symbol = next(
                (
                    x
                    for x in in_row
                    if x in {
                        "▽",
                        "▲",
                    }
                ),
                "",
            )

            if (
                out_symbol != "▽"
                or in_symbol != "▲"
            ):
                unresolved.append({
                    "reason": (
                        "invalid_substitution_"
                        "pair"
                    ),
                    "out_row": out_row,
                    "in_row": in_row,
                })

                continue

            out_name = (
                out_row[2]
                if len(out_row) > 2
                else ""
            )

            in_name = (
                in_row[2]
                if len(in_row) > 2
                else ""
            )

            minute_raw = (
                out_row[3]
                if len(out_row) > 3
                else ""
            )

            side = _infer_side(
                [
                    out_name,
                    in_name,
                ],
                squad_names,
                expected=expected_side,
            )

            if side is None:
                unresolved.append({
                    "reason": (
                        "substitution_side_"
                        "unresolved"
                    ),
                    "out_name": out_name,
                    "in_name": in_name,
                    "minute": minute_raw,
                })

                continue

            events.append({
                "type": (
                    "substitution"
                ),
                "side": side,
                "out_name": out_name,
                "in_name": in_name,
                **_parse_minute(
                    minute_raw
                ),
            })

    return (
        events,
        unresolved,
    )


# =============================================================================
# CARDS
# =============================================================================


def _parse_card_section(
    parsed,
    squad_names,
    *,
    section,
    event_type,
):
    tables = [
        table
        for table in _section_tables(
            parsed,
            section,
        )
        if table["rows"]
    ]

    events = []
    unresolved = []

    for table_index, table in enumerate(
        tables
    ):
        expected_side = None

        if len(tables) == 2:
            expected_side = (
                "home"
                if table_index == 0
                else "away"
            )

        for row in table["rows"]:
            if len(row) < 3:
                continue

            name = row[2]

            if not name:
                continue

            minute_raw = (
                row[3]
                if len(row) > 3
                else ""
            )

            side = _infer_side(
                [name],
                squad_names,
                expected=expected_side,
            )

            if side is None:
                unresolved.append({
                    "reason": (
                        f"{event_type}_"
                        "side_unresolved"
                    ),
                    "player_name": name,
                    "minute": minute_raw,
                })

                continue

            events.append({
                "type": event_type,
                "side": side,
                "player_name": name,
                **_parse_minute(
                    minute_raw
                ),
            })

    return (
        events,
        unresolved,
    )


# =============================================================================
# PLAYER EVENT ANNOTATION
# =============================================================================


def _annotate_players(
    players,
    events,
):
    by_key = defaultdict(
        list
    )

    for event in events:
        event_type = event[
            "type"
        ]

        if event_type == (
            "substitution"
        ):
            by_key[
                (
                    event["side"],
                    event[
                        "out_name"
                    ],
                )
            ].append({
                "type": "sub_out",
                "minute": (
                    event["minute"]
                ),
                "stoppage": (
                    event["stoppage"]
                ),
                "minute_total": (
                    event[
                        "minute_total"
                    ]
                ),
                "raw": event["raw"],
            })

            by_key[
                (
                    event["side"],
                    event[
                        "in_name"
                    ],
                )
            ].append({
                "type": "sub_in",
                "minute": (
                    event["minute"]
                ),
                "stoppage": (
                    event["stoppage"]
                ),
                "minute_total": (
                    event[
                        "minute_total"
                    ]
                ),
                "raw": event["raw"],
            })

        else:
            by_key[
                (
                    event["side"],
                    event[
                        "player_name"
                    ],
                )
            ].append({
                "type": event_type,
                "minute": (
                    event["minute"]
                ),
                "stoppage": (
                    event["stoppage"]
                ),
                "minute_total": (
                    event[
                        "minute_total"
                    ]
                ),
                "raw": event["raw"],
            })

    for player in players:
        player["events"] = list(
            by_key.get(
                (
                    player["side"],
                    player["name"],
                ),
                [],
            )
        )


# =============================================================================
# TEAM STATS
# =============================================================================


def _parse_team_stats(parsed):
    shots = _neighboring_stat(
        parsed.tokens,
        "SH",
    )

    corners = _neighboring_stat(
        parsed.tokens,
        "CK",
    )

    free_kicks = _neighboring_stat(
        parsed.tokens,
        "FK",
    )

    if (
        shots is None
        or corners is None
        or free_kicks is None
    ):
        return {}

    return {
        "home_shots": shots[0],
        "away_shots": shots[1],
        "home_corners": corners[0],
        "away_corners": corners[1],
        "home_free_kicks": (
            free_kicks[0]
        ),
        "away_free_kicks": (
            free_kicks[1]
        ),
    }


# =============================================================================
# PUBLIC NORMALIZER
# =============================================================================


def normalize_sfms02(html):
    parsed = SFMS02Parser()
    parsed.feed(html)

    players = _parse_lineups(
        parsed
    )

    squad_names = (
        _squad_name_sets(
            players
        )
    )

    substitutions, sub_bad = (
        _parse_substitutions(
            parsed,
            squad_names,
        )
    )

    yellows, yellow_bad = (
        _parse_card_section(
            parsed,
            squad_names,
            section="警告",
            event_type=(
                "yellow_card"
            ),
        )
    )

    reds = []
    red_bad = []

    for section in (
        "退場",
        "退場者",
    ):
        found, bad = (
            _parse_card_section(
                parsed,
                squad_names,
                section=section,
                event_type=(
                    "red_card"
                ),
            )
        )

        reds.extend(
            found
        )

        red_bad.extend(
            bad
        )

    events = [
        *substitutions,
        *yellows,
        *reds,
    ]

    unresolved_events = [
        *sub_bad,
        *yellow_bad,
        *red_bad,
    ]

    _annotate_players(
        players,
        events,
    )

    stats = _parse_team_stats(
        parsed
    )

    home_players = [
        x
        for x in players
        if x["side"] == "home"
    ]

    away_players = [
        x
        for x in players
        if x["side"] == "away"
    ]

    home_starters = sum(
        x["starter"]
        for x in home_players
    )

    away_starters = sum(
        x["starter"]
        for x in away_players
    )

    home_bench = (
        len(home_players)
        - home_starters
    )

    away_bench = (
        len(away_players)
        - away_starters
    )

    lineup_ok = (
        home_starters == 11
        and away_starters == 11
        and home_bench > 0
        and away_bench > 0
    )

    stats_ok = (
        len(stats) == 6
    )

    events_ok = (
        len(
            unresolved_events
        ) == 0
    )

    return {
        "normalization_version": (
            NORMALIZATION_VERSION
        ),
        "players": players,
        "events": events,
        "substitutions": (
            substitutions
        ),
        "yellow_cards": yellows,
        "red_cards": reds,
        "unresolved_events": (
            unresolved_events
        ),
        "stats": stats,
        "home_starter_count": (
            home_starters
        ),
        "away_starter_count": (
            away_starters
        ),
        "home_squad_count": (
            len(home_players)
        ),
        "away_squad_count": (
            len(away_players)
        ),
        "home_bench_count": (
            home_bench
        ),
        "away_bench_count": (
            away_bench
        ),
        "lineup_ok": lineup_ok,
        "stats_ok": stats_ok,
        "events_ok": events_ok,
    }
