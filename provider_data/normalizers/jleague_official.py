from __future__ import annotations

import html as html_lib
import json
import re
from collections import defaultdict
from html.parser import HTMLParser


NORMALIZATION_VERSION = "jleague_official_v2"


# =============================================================================
# VISIBLE HTML
# =============================================================================


class VisibleTokenParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tokens = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()

        if tag in {"script", "style", "noscript"}:
            self._skip += 1
            return

        if self._skip:
            return

        if tag == "img":
            attrs = dict(attrs)
            alt = (attrs.get("alt") or "").strip()

            if alt:
                self.tokens.append(
                    html_lib.unescape(alt)
                )

    def handle_endtag(self, tag):
        if (
            tag.lower()
            in {"script", "style", "noscript"}
            and self._skip
        ):
            self._skip -= 1

    def handle_data(self, data):
        if self._skip:
            return

        value = " ".join(
            html_lib.unescape(data).split()
        )

        if value:
            self.tokens.append(value)


def visible_tokens(html):
    parser = VisibleTokenParser()
    parser.feed(html)
    return parser.tokens


# =============================================================================
# SCORE
# =============================================================================


def parse_score(tokens, home_name, away_name):
    flat = " ".join(tokens[:700])

    pattern = re.compile(
        re.escape(home_name)
        + r".{0,250}?"
        + r"(\d+)\s*-\s*(\d+)"
        + r".{0,250}?"
        + re.escape(away_name),
        re.I,
    )

    match = pattern.search(flat)

    if not match:
        return None, None

    return (
        int(match.group(1)),
        int(match.group(2)),
    )


# =============================================================================
# EXACT PLAYER ID MAP FROM REACT FLIGHT OBJECTS
# =============================================================================


def _json_object_spans(text, max_size=5000):
    """
    Yield balanced {...} spans while respecting JSON strings.

    Smallest nested objects are yielded first because they close first.
    """
    stack = []
    in_string = False
    escaped = False

    for index, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
                continue

            if ch == "\\":
                escaped = True
                continue

            if ch == '"':
                in_string = False

            continue

        if ch == '"':
            in_string = True

        elif ch == "{":
            stack.append(index)

        elif ch == "}" and stack:
            start = stack.pop()

            if index + 1 - start <= max_size:
                yield (
                    start,
                    index + 1,
                )


def _walk_player_fields(value):
    ids = set()
    player_names = set()
    generic_names = set()

    def walk(obj):
        if isinstance(obj, dict):
            for key, val in obj.items():
                if (
                    key == "playerId"
                    and val is not None
                ):
                    pid = str(val).strip()

                    if pid.isdigit():
                        ids.add(pid)

                elif (
                    key == "playerName"
                    and isinstance(val, str)
                ):
                    name = " ".join(
                        val.split()
                    )

                    if name:
                        player_names.add(name)

                elif (
                    key == "name"
                    and isinstance(val, str)
                ):
                    name = " ".join(
                        val.split()
                    )

                    if name:
                        generic_names.add(name)

                walk(val)

        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(value)

    names = (
        player_names
        if player_names
        else generic_names
    )

    return ids, names


def build_player_id_map(flight):
    """
    Map exact player name -> provider player ID.

    Critical rule:
    ID and name must coexist in the SAME balanced JSON object.
    We never use textual proximity.
    """
    candidates = defaultdict(set)

    for start, end in _json_object_spans(
        flight
    ):
        fragment = flight[start:end]

        if '"playerId"' not in fragment:
            continue

        if (
            '"playerName"' not in fragment
            and '"name"' not in fragment
        ):
            continue

        try:
            obj = json.loads(fragment)
        except Exception:
            continue

        ids, names = _walk_player_fields(
            obj
        )

        # A per-player object must resolve to exactly
        # one native player ID.
        if len(ids) != 1:
            continue

        pid = next(iter(ids))

        for name in names:
            candidates[
                name.casefold()
            ].add(pid)

    result = {}

    for name, ids in candidates.items():
        if len(ids) == 1:
            result[name] = next(iter(ids))

    return result


# =============================================================================
# STARTING XI
# =============================================================================


POSITION_RE = re.compile(
    r"^(GK|DF|MF|FW)\s+(\d+)$",
    re.I,
)


def parse_starting_lineup(tokens, flight):
    try:
        start = next(
            i
            for i, token in enumerate(tokens)
            if token
            == "Starting Line-ups Announcement"
        )
    except StopIteration:
        return {
            "players": [],
            "home_formation": "",
            "away_formation": "",
            "player_id_map_size": 0,
        }

    end = min(
        (
            i
            for i in range(
                start + 1,
                len(tokens),
            )
            if tokens[i]
            in {
                "Preview",
                "Featured Players",
            }
        ),
        default=min(
            len(tokens),
            start + 300,
        ),
    )

    block = tokens[start:end]

    player_map = build_player_id_map(
        flight
    )

    players = []

    i = 0

    while i < len(block) - 1:
        match = POSITION_RE.match(
            block[i]
        )

        if not match:
            i += 1
            continue

        position = (
            match.group(1)
            .upper()
        )

        shirt = match.group(2)

        name = " ".join(
            block[i + 1].split()
        )

        if (
            not name
            or len(name) > 100
            or name in {
                "Formation",
                "Preview",
            }
        ):
            i += 1
            continue

        player_id = player_map.get(
            name.casefold(),
            "",
        )

        players.append(
            {
                "position_group": position,
                "shirt_number": shirt,
                "player_name": name,
                "external_player_id": (
                    player_id
                ),
            }
        )

        i += 2

    if len(players) >= 22:
        players = players[:22]

        # Official page layout is:
        # home GK, away GK,
        # home DF, away DF, ...
        for index, player in enumerate(
            players
        ):
            player["side"] = (
                "home"
                if index % 2 == 0
                else "away"
            )

            player["row_index"] = (
                index // 2
            )

            player["starter"] = True

    else:
        for index, player in enumerate(
            players
        ):
            player["side"] = ""
            player["row_index"] = index
            player["starter"] = True

    formation_values = re.findall(
        r'"formation":"'
        r'([0-9]+(?:-[0-9]+){1,4})"',
        flight,
    )

    home_formation = (
        formation_values[0]
        if len(formation_values) >= 1
        else ""
    )

    away_formation = (
        formation_values[1]
        if len(formation_values) >= 2
        else ""
    )

    return {
        "players": players,
        "home_formation": (
            home_formation
        ),
        "away_formation": (
            away_formation
        ),
        "player_id_map_size": (
            len(player_map)
        ),
    }


# =============================================================================
# TEAM MATCH STATS
# =============================================================================


STAT_LABELS = (
    "Shots",
    "Shots on Target",
    "Possession (%)",
    "Pass accuracy (%)",
    "Offsides",
    "Corner kicks",
    "Free kicks",
    "YC / RC",
)


def _numeric_value(token):
    value = token.strip()

    # Ignore values containing additional prose.
    if len(value) > 20:
        return None

    value = (
        value
        .replace(",", "")
        .replace("％", "%")
    )

    if value.endswith("%"):
        value = value[:-1]

    if not re.fullmatch(
        r"-?\d+(?:\.\d+)?",
        value,
    ):
        return None

    number = float(value)

    if number.is_integer():
        return int(number)

    return number


def _nearest_numbers_before(
    tokens,
    index,
    count,
    max_scan=40,
):
    values = []

    for i in range(
        index - 1,
        max(-1, index - max_scan - 1),
        -1,
    ):
        value = _numeric_value(
            tokens[i]
        )

        if value is None:
            continue

        values.append(value)

        if len(values) == count:
            break

    values.reverse()

    return values


def _nearest_numbers_after(
    tokens,
    index,
    count,
    max_scan=40,
):
    values = []

    for i in range(
        index + 1,
        min(
            len(tokens),
            index + max_scan + 1,
        ),
    ):
        value = _numeric_value(
            tokens[i]
        )

        if value is None:
            continue

        values.append(value)

        if len(values) == count:
            break

    return values


def _valid_team_stats(values):
    if len(values) != 9:
        return False

    (
        shots,
        shots_on_target,
        possession,
        pass_accuracy,
        offsides,
        corners,
        free_kicks,
        yellow,
        red,
    ) = values

    return (
        shots >= 0
        and 0 <= shots_on_target <= shots
        and 0 <= possession <= 100
        and 0 <= pass_accuracy <= 100
        and offsides >= 0
        and corners >= 0
        and free_kicks >= 0
        and yellow >= 0
        and red >= 0
    )


def _find_stat_label_block(tokens):
    """
    Find the exact Full Time comparison label block.

    Labels may have a small amount of decorative
    content between them, so allow a few tokens.
    """
    candidates = []

    for index, token in enumerate(tokens):
        if token != STAT_LABELS[0]:
            continue

        positions = [index]
        cursor = index + 1
        ok = True

        for label in STAT_LABELS[1:]:
            found = None

            for j in range(
                cursor,
                min(
                    len(tokens),
                    cursor + 6,
                ),
            ):
                if tokens[j] == label:
                    found = j
                    break

            if found is None:
                ok = False
                break

            positions.append(found)
            cursor = found + 1

        if ok:
            candidates.append(
                positions
            )

    return candidates


def parse_team_stats(tokens):
    candidates = []

    for positions in _find_stat_label_block(
        tokens
    ):
        first_label = positions[0]
        last_label = positions[-1]

        home = _nearest_numbers_before(
            tokens,
            first_label,
            9,
            max_scan=35,
        )

        away = _nearest_numbers_after(
            tokens,
            last_label,
            9,
            max_scan=35,
        )

        if not _valid_team_stats(home):
            continue

        if not _valid_team_stats(away):
            continue

        possession_error = abs(
            100
            - (
                home[2]
                + away[2]
            )
        )

        if possession_error > 2:
            continue

        candidates.append(
            (
                possession_error,
                home,
                away,
            )
        )

    if not candidates:
        return {}

    _, home, away = min(
        candidates,
        key=lambda row: row[0],
    )

    names = (
        "shots",
        "shots_on_goal",
        "ball_possession",
        "pass_accuracy_pct",
        "offsides",
        "corners",
        "free_kicks",
        "yellow_cards",
        "red_cards",
    )

    stats = {}

    for index, name in enumerate(
        names
    ):
        stats[
            f"home_{name}"
        ] = home[index]

        stats[
            f"away_{name}"
        ] = away[index]

    return stats


# =============================================================================
# TEAM MATCH STATS — HTML STRUCTURAL PARSER v3
# =============================================================================


def _segment_numeric_values(segment):
    """
    Extract visible numeric values from one
    o-team-comparison__stats-info block.

    Examples:
        13
        56 %
        yellow card / 2 / red card / 0
    """
    tokens = visible_tokens(
        segment
    )

    values = []

    for token in tokens:
        value = (
            token.strip()
            .replace(",", "")
            .replace("％", "%")
        )

        if value.endswith("%"):
            value = value[:-1]

        if not re.fullmatch(
            r"-?\d+(?:\.\d+)?",
            value,
        ):
            continue

        number = float(value)

        if number.is_integer():
            number = int(number)

        values.append(number)

    return values


def parse_team_stats_html(html):
    """
    Parse the official full-time team comparison.

    Real page structure:

        home stat blocks
        title column
        away stat blocks

    We specifically select the title column containing
    Possession so that the later player-comparison block
    cannot be mistaken for team match statistics.
    """

    title_re = re.compile(
        r'class="[^"]*'
        r'o-team-comparison__stats-title-col'
        r'[^"]*"'
    )

    home_re = re.compile(
        r'class="[^"]*'
        r'o-team-comparison__stats-info--home'
        r'[^"]*"'
    )

    away_re = re.compile(
        r'class="[^"]*'
        r'o-team-comparison__stats-info--away'
        r'[^"]*"'
    )

    titles = list(
        title_re.finditer(html)
    )

    home_markers = list(
        home_re.finditer(html)
    )

    away_markers = list(
        away_re.finditer(html)
    )

    if not titles:
        return {}

    # -------------------------------------------------------------
    # Find MAIN TEAM title block.
    #
    # The player-vs-player comparison also contains Shots etc,
    # but does NOT contain Possession.
    # -------------------------------------------------------------

    title = None

    for candidate in titles:
        window = html[
            candidate.start():
            min(
                len(html),
                candidate.start() + 7000,
            )
        ]

        required = (
            "Shots",
            "Shots on Target",
            "Possession",
            "Pass accuracy",
            "Offsides",
            "Corner kicks",
            "Free kicks",
            "YC / RC",
        )

        if all(
            value in window
            for value in required
        ):
            title = candidate
            break

    if title is None:
        return {}

    title_pos = title.start()

    # -------------------------------------------------------------
    # Each side has 8 metric containers:
    #
    # 1 shots
    # 2 shots on target
    # 3 possession
    # 4 pass accuracy
    # 5 offsides
    # 6 corners
    # 7 free kicks
    # 8 YC / RC  -> two numeric values
    # -------------------------------------------------------------

    home_before = [
        m
        for m in home_markers
        if m.start() < title_pos
    ]

    away_after = [
        m
        for m in away_markers
        if m.start() > title_pos
    ]

    if (
        len(home_before) < 8
        or len(away_after) < 8
    ):
        return {}

    home_selected = home_before[-8:]
    away_selected = away_after[:8]

    # All relevant structural markers are useful as
    # safe boundaries between metric containers.
    boundaries = sorted(
        {
            m.start()
            for m in (
                home_markers
                + away_markers
                + titles
            )
        }
    )

    def segment_for(marker):
        start = marker.start()

        end = len(html)

        for boundary in boundaries:
            if boundary > start:
                end = boundary
                break

        # Safety ceiling: a metric block should never
        # need tens of KB.
        end = min(
            end,
            start + 6000,
        )

        return html[start:end]

    home_groups = [
        _segment_numeric_values(
            segment_for(marker)
        )
        for marker in home_selected
    ]

    away_groups = [
        _segment_numeric_values(
            segment_for(marker)
        )
        for marker in away_selected
    ]

    # First seven metrics = one number each.
    if any(
        len(group) < 1
        for group in (
            home_groups[:7]
            + away_groups[:7]
        )
    ):
        return {}

    # Cards = yellow + red.
    if (
        len(home_groups[7]) < 2
        or len(away_groups[7]) < 2
    ):
        return {}

    home = [
        home_groups[0][0],  # shots
        home_groups[1][0],  # shots on target
        home_groups[2][0],  # possession
        home_groups[3][0],  # pass accuracy
        home_groups[4][0],  # offsides
        home_groups[5][0],  # corners
        home_groups[6][0],  # free kicks
        home_groups[7][0],  # yellow
        home_groups[7][1],  # red
    ]

    away = [
        away_groups[0][0],
        away_groups[1][0],
        away_groups[2][0],
        away_groups[3][0],
        away_groups[4][0],
        away_groups[5][0],
        away_groups[6][0],
        away_groups[7][0],
        away_groups[7][1],
    ]

    if not _valid_team_stats(home):
        return {}

    if not _valid_team_stats(away):
        return {}

    # Strong sanity check.
    if abs(
        100
        - (
            home[2]
            + away[2]
        )
    ) > 2:
        return {}

    names = (
        "shots",
        "shots_on_goal",
        "ball_possession",
        "pass_accuracy_pct",
        "offsides",
        "corners",
        "free_kicks",
        "yellow_cards",
        "red_cards",
    )

    stats = {}

    for index, name in enumerate(
        names
    ):
        stats[
            f"home_{name}"
        ] = home[index]

        stats[
            f"away_{name}"
        ] = away[index]

    return stats


# =============================================================================
# TEAM MATCH STATS — TOKEN STREAM PARSER v4
# =============================================================================

NORMALIZATION_VERSION = "jleague_official_v4"


def _next_numeric(tokens, start, stop):
    for i in range(start, min(stop, len(tokens))):
        value = _numeric_value(tokens[i])

        if value is not None:
            return i, value

    return None, None


def _previous_numerics(tokens, end, count, max_scan=50):
    values = []

    lower = max(
        0,
        end - max_scan,
    )

    for i in range(end - 1, lower - 1, -1):
        value = _numeric_value(tokens[i])

        if value is None:
            continue

        values.append(value)

        if len(values) == count:
            break

    values.reverse()
    return values


def _find_token(tokens, value, start, stop):
    for i in range(
        start,
        min(stop, len(tokens)),
    ):
        if tokens[i].casefold() == value.casefold():
            return i

    return None


def _parse_cards_forward(tokens, start, stop):
    yellow_index = _find_token(
        tokens,
        "yellow card",
        start,
        stop,
    )

    if yellow_index is None:
        return None

    _, yellow = _next_numeric(
        tokens,
        yellow_index + 1,
        min(stop, yellow_index + 5),
    )

    red_index = _find_token(
        tokens,
        "red card",
        yellow_index + 1,
        stop,
    )

    if red_index is None:
        return None

    _, red = _next_numeric(
        tokens,
        red_index + 1,
        min(stop, red_index + 5),
    )

    if yellow is None or red is None:
        return None

    return yellow, red


def _parse_away_after_labels(tokens, start):
    """
    Actual visible-token order after YC / RC:

        shots
        shots_on_target
        possession
        %
        pass_accuracy
        %
        offsides
        corners
        free_kicks
        yellow card
        YC
        red card
        RC
    """
    cursor = start
    scalars = []

    # Seven scalar metrics before cards.
    while (
        cursor < len(tokens)
        and len(scalars) < 7
        and cursor < start + 25
    ):
        # Cards must not be crossed accidentally.
        if tokens[cursor].casefold() in {
            "yellow card",
            "red card",
        }:
            break

        value = _numeric_value(
            tokens[cursor]
        )

        if value is not None:
            scalars.append(value)

        cursor += 1

    if len(scalars) != 7:
        return None

    cards = _parse_cards_forward(
        tokens,
        cursor,
        min(
            len(tokens),
            cursor + 15,
        ),
    )

    if cards is None:
        return None

    return [
        *scalars,
        cards[0],
        cards[1],
    ]


def _parse_home_before_labels(tokens, label_start):
    """
    Actual visible-token order before the title column ends with:

        ...
        shots
        shots_on_target
        possession
        %
        pass_accuracy
        %
        offsides
        corners
        free_kicks
        yellow card
        YC
        red card
        RC
        [TITLE BLOCK STARTS]

    Anchor on the nearest yellow/red card pair before Shots.
    """
    yellow_index = None

    for i in range(
        label_start - 1,
        max(-1, label_start - 50),
        -1,
    ):
        if tokens[i].casefold() == "yellow card":
            yellow_index = i
            break

    if yellow_index is None:
        return None

    # Seven numbers immediately preceding the card section.
    scalars = _previous_numerics(
        tokens,
        yellow_index,
        7,
        max_scan=35,
    )

    if len(scalars) != 7:
        return None

    _, yellow = _next_numeric(
        tokens,
        yellow_index + 1,
        min(
            label_start,
            yellow_index + 5,
        ),
    )

    red_index = _find_token(
        tokens,
        "red card",
        yellow_index + 1,
        label_start,
    )

    if red_index is None:
        return None

    _, red = _next_numeric(
        tokens,
        red_index + 1,
        label_start,
    )

    if yellow is None or red is None:
        return None

    return [
        *scalars,
        yellow,
        red,
    ]


def parse_team_stats_html(html):
    tokens = visible_tokens(html)

    candidates = []

    for shots_index, token in enumerate(tokens):
        if token != "Shots":
            continue

        # Main team comparison MUST contain Possession.
        search_end = min(
            len(tokens),
            shots_index + 25,
        )

        possession_index = _find_token(
            tokens,
            "Possession",
            shots_index,
            search_end,
        )

        if possession_index is None:
            # This rejects player-comparison blocks.
            continue

        shots_on_target_index = _find_token(
            tokens,
            "Shots on Target",
            shots_index,
            search_end,
        )

        pass_index = _find_token(
            tokens,
            "Pass accuracy",
            shots_index,
            search_end,
        )

        offsides_index = _find_token(
            tokens,
            "Offsides",
            shots_index,
            search_end,
        )

        corners_index = _find_token(
            tokens,
            "Corner kicks",
            shots_index,
            search_end,
        )

        free_index = _find_token(
            tokens,
            "Free kicks",
            shots_index,
            search_end,
        )

        cards_index = _find_token(
            tokens,
            "YC / RC",
            shots_index,
            search_end,
        )

        positions = (
            shots_index,
            shots_on_target_index,
            possession_index,
            pass_index,
            offsides_index,
            corners_index,
            free_index,
            cards_index,
        )

        if any(
            value is None
            for value in positions
        ):
            continue

        # Ensure labels occur in the proper order.
        if list(positions) != sorted(positions):
            continue

        home = _parse_home_before_labels(
            tokens,
            shots_index,
        )

        away = _parse_away_after_labels(
            tokens,
            cards_index + 1,
        )

        if home is None or away is None:
            continue

        if not _valid_team_stats(home):
            continue

        if not _valid_team_stats(away):
            continue

        possession_error = abs(
            100
            - (
                home[2]
                + away[2]
            )
        )

        if possession_error > 2:
            continue

        candidates.append(
            (
                possession_error,
                shots_index,
                home,
                away,
            )
        )

    if not candidates:
        return {}

    _, _, home, away = min(
        candidates,
        key=lambda row: (
            row[0],
            row[1],
        ),
    )

    names = (
        "shots",
        "shots_on_goal",
        "ball_possession",
        "pass_accuracy_pct",
        "offsides",
        "corners",
        "free_kicks",
        "yellow_cards",
        "red_cards",
    )

    stats = {}

    for index, name in enumerate(names):
        stats[f"home_{name}"] = home[index]
        stats[f"away_{name}"] = away[index]

    return stats


# =============================================================================
# TEAM MATCH STATS — NEXT.JS SUSPENSE BLOCK PARSER v5
# =============================================================================

NORMALIZATION_VERSION = "jleague_official_v5"


_HIDDEN_BLOCK_RE = re.compile(
    r'<div hidden id="(?P<sid>S:[^"]+)">'
    r'(?P<body>.*?)'
    r'</div><script>\$RS\("(?P=sid)","P:[^"]+"\)</script>',
    re.S,
)

_POINT_RE = re.compile(
    r'<p[^>]*'
    r'o-team-comparison__stats-(?:card-)?points'
    r'[^>]*>(.*?)</p>',
    re.S,
)

_TAG_RE = re.compile(
    r'<[^>]+>'
)


def _hidden_block_values(body):
    values = []

    for raw in _POINT_RE.findall(body):
        raw = re.sub(
            r'<!--.*?-->',
            '',
            raw,
            flags=re.S,
        )

        raw = _TAG_RE.sub(
            '',
            raw,
        )

        raw = html_lib.unescape(
            raw
        ).strip()

        raw = (
            raw
            .replace(',', '')
            .replace('％', '%')
        )

        if raw.endswith('%'):
            raw = raw[:-1]

        try:
            number = float(raw)
        except Exception:
            continue

        if number.is_integer():
            number = int(number)

        values.append(number)

    return values


def _team_comparison_blocks(html):
    blocks = []

    for match in _HIDDEN_BLOCK_RE.finditer(
        html
    ):
        body = match.group("body")

        kind = None

        if (
            "o-team-comparison__stats-info--home"
            in body
        ):
            kind = "home"

        elif (
            "o-team-comparison__stats-info--away"
            in body
        ):
            kind = "away"

        elif (
            "o-team-comparison__stats-title-col"
            in body
            and "Shots" in body
            and "Shots on Target" in body
            and "Possession" in body
            and "Pass accuracy" in body
            and "Offsides" in body
            and "Corner kicks" in body
            and "Free kicks" in body
            and "YC / RC" in body
        ):
            kind = "title"

        if kind:
            blocks.append(
                {
                    "start": match.start(),
                    "sid": match.group("sid"),
                    "kind": kind,
                    "values": (
                        _hidden_block_values(
                            body
                        )
                    ),
                }
            )

    return blocks


def _valid_head4(values):
    if len(values) != 4:
        return False

    shots, on_target, possession, pass_accuracy = values

    return (
        shots >= 0
        and 0 <= on_target <= shots
        and 0 <= possession <= 100
        and 0 <= pass_accuracy <= 100
    )


def _select_home_head4(
    prefix_values,
    away_possession,
):
    """
    Select the four leading home metrics:

        shots
        shots_on_target
        possession
        pass_accuracy

    The current Next.js stream may append unrelated
    values to the same early hidden block.

    Use football constraints + possession complement.
    """
    candidates = []

    for i in range(
        0,
        len(prefix_values) - 3,
    ):
        values = prefix_values[
            i:i + 4
        ]

        if not _valid_head4(values):
            continue

        possession_error = abs(
            100
            - (
                values[2]
                + away_possession
            )
        )

        candidates.append(
            (
                possession_error,
                i,
                values,
            )
        )

    if not candidates:
        return None

    possession_error, _, values = min(
        candidates,
        key=lambda row: (
            row[0],
            row[1],
        ),
    )

    if possession_error > 2:
        return None

    return values


def _select_home_tail(home_blocks):
    """
    Find the structural tail immediately before title:

        offsides     [1]
        corners      [5]
        free kicks   [12]
        cards        [2, 0]

    Returns:
        (start_index, [offsides,corners,fk,yc,rc])
    """
    if len(home_blocks) < 4:
        return None

    for i in range(
        len(home_blocks) - 4,
        -1,
        -1,
    ):
        a, b, c, d = home_blocks[
            i:i + 4
        ]

        av = a["values"]
        bv = b["values"]
        cv = c["values"]
        dv = d["values"]

        if (
            len(av) >= 1
            and len(bv) >= 1
            and len(cv) >= 1
            and len(dv) >= 2
        ):
            return (
                i,
                [
                    av[0],
                    bv[0],
                    cv[0],
                    dv[0],
                    dv[1],
                ],
            )

    return None


def _select_away9(away_blocks):
    """
    Main away block normally contains all nine values.

    Prefer the first post-title away block with >=9 values.
    """
    for block in away_blocks:
        values = block["values"]

        if len(values) >= 9:
            candidate = values[:9]

            if _valid_team_stats(
                candidate
            ):
                return candidate

    # Fallback for layouts where away values are
    # split between several Suspense blocks.
    flat = []

    for block in away_blocks:
        flat.extend(
            block["values"]
        )

        if len(flat) >= 9:
            candidate = flat[:9]

            if _valid_team_stats(
                candidate
            ):
                return candidate

    return None


def parse_team_stats_html(html):
    blocks = _team_comparison_blocks(
        html
    )

    title_indexes = [
        i
        for i, block in enumerate(blocks)
        if block["kind"] == "title"
    ]

    candidates = []

    for title_index in title_indexes:
        home_blocks = [
            block
            for block in blocks[:title_index]
            if block["kind"] == "home"
        ]

        away_blocks = [
            block
            for block in blocks[
                title_index + 1:
            ]
            if block["kind"] == "away"
        ]

        away = _select_away9(
            away_blocks
        )

        if away is None:
            continue

        tail_result = _select_home_tail(
            home_blocks
        )

        if tail_result is None:
            continue

        tail_index, tail = tail_result

        prefix_values = []

        for block in home_blocks[
            :tail_index
        ]:
            prefix_values.extend(
                block["values"]
            )

        head = _select_home_head4(
            prefix_values,
            away_possession=away[2],
        )

        if head is None:
            continue

        home = [
            *head,
            *tail,
        ]

        if not _valid_team_stats(
            home
        ):
            continue

        possession_error = abs(
            100
            - (
                home[2]
                + away[2]
            )
        )

        if possession_error > 2:
            continue

        candidates.append(
            (
                possession_error,
                title_index,
                home,
                away,
            )
        )

    if not candidates:
        return {}

    _, _, home, away = min(
        candidates,
        key=lambda row: (
            row[0],
            row[1],
        ),
    )

    names = (
        "shots",
        "shots_on_goal",
        "ball_possession",
        "pass_accuracy_pct",
        "offsides",
        "corners",
        "free_kicks",
        "yellow_cards",
        "red_cards",
    )

    stats = {}

    for index, name in enumerate(
        names
    ):
        stats[
            f"home_{name}"
        ] = home[index]

        stats[
            f"away_{name}"
        ] = away[index]

    return stats
