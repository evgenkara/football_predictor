"""Offline, fail-closed PFL /game/index timeline parser.

Verified against official /game/index/16198, 16200, 16201, 16196,
16734 and 16635. icon-autogoal identifies the defender who scored
against their team; 16734 also joins own goal and substitution in one
timeline card. Goal totals are credited to the *opposing* team.
Unknown glyphs remain blocked. No network, no guesswork.
"""
from __future__ import annotations

import re
import unicodedata
from html.parser import HTMLParser

from provider_data.services.pfl_postmatch_protocol import verified_finished_link

VERSION = "pfl_postmatch_timeline_v7"
MINUTE = re.compile(r"^(?P<elapsed>\d{1,3})(?:\+(?P<extra>\d{1,2}))?$")
PERSON = re.compile(
    r"^[А-ЯІЇЄҐЁ][А-ЯІЇЄҐЁа-яіїєґё'’\-]+"
    r"(?:\s+[А-ЯІЇЄҐЁ][А-ЯІЇЄҐЁа-яіїєґё'’\-]+){1,2}$"
)

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr"}


class _Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag="", attrs=None):
        self.tag = tag
        self.attrs = dict(attrs or [])
        self.children = []


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(_Node(tag, attrs))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        if data.strip():
            self.stack[-1].children.append(data)


def _walk(node):
    pending = [node]
    while pending:
        item = pending.pop()
        if isinstance(item, _Node):
            yield item
            pending.extend(reversed(item.children))


def _classes(node):
    return set((node.attrs.get("class") or "").split())


def _text(node):
    pending = [node]
    parts = []
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            parts.append(item)
        else:
            pending.extend(reversed(item.children))
    return " ".join(" ".join(parts).split())


# Recognized V1-V4 glyph semantics only. v5 does not invent a semantic for
# icon-ball-miss = missed penalty, corroborated by official PFL match
# reports for 16721/16722 (Bilous/Chornyi) and 16184/16183
# (Kolesnyk/Makuana): no goal is added. icon-cards is source-
# corroborated second-yellow dismissal: PFL 16630 Kanтур yellow 7',
# dismissed 71' in official PFL league report dated 2026-09-19.
KNOWN_ICONS = {
    "icon-change", "icon-yellow", "icon-ball", "icon-ball-plus",
    "icon-red", "icon-autogoal", "icon-cards", "icon-ball-miss",
}


def _icons(node):
    return [
        cls for element in _walk(node) for cls in _classes(element)
        if cls.startswith("icon-") and cls != "icon-group"
    ]


def _outside_expanded_icons(node):
    """Visible card icon order, omitting popover copies of the same icons."""
    result = []
    pending = [node]
    while pending:
        item = pending.pop()
        if not isinstance(item, _Node):
            continue
        if "expanded" in _classes(item):
            continue
        result.extend(
            c for c in _classes(item)
            if c.startswith("icon-") and c != "icon-group"
        )
        pending.extend(reversed(item.children))
    return result


def _leaf_names(node, allowed_names):
    # Unlike the obsolete 2-3-token regex, official match rosters can
    # contain 4-6-word Ukrainian transliterations. Trust ONLY exact names
    # independently extracted from this match's validated /game/print XI
    # or bench. Never segment names heuristically on spaces.
    candidates = [
        _text(n) for n in _walk(node)
        if n.tag == "div" and _classes(n) == {"row"} and _text(n)
    ]
    if any(_identity_name(name) not in allowed_names for name in candidates):
        raise ValueError("Official timeline name absent from verified match roster")
    return candidates


def _read_timeline(html, allowed_names):
    if not isinstance(html, str) or not 200 <= len(html) <= 1_200_000:
        raise ValueError("Invalid saved PFL index HTML")
    if not isinstance(allowed_names, set) or not allowed_names:
        raise ValueError("Verified match roster identities required")
    tree = _Tree()
    tree.feed(html)
    cards = [
        n for n in _walk(tree.root)
        if n.tag == "div" and "timeline_card" in _classes(n)
    ]
    if not cards:
        raise ValueError("Missing official timeline cards")
    found = []
    for card in cards:
        minute_texts = {
            _text(n) for n in _walk(card)
            if {"small", "text-muted"} <= _classes(n)
        }
        if len(minute_texts) != 1:
            raise ValueError("Ambiguous official timeline minute")
        token = MINUTE.fullmatch(next(iter(minute_texts)))
        if not token:
            raise ValueError("Unsupported official timeline minute")
        elapsed = int(token["elapsed"])
        extra = int(token["extra"] or 0)
        if not 1 <= elapsed <= 120 or not 0 <= extra <= 20:
            raise ValueError("Timeline minute outside football bounds")
        expanded = [
            n for n in _walk(card)
            if n.tag == "div" and "expanded" in _classes(n)
        ]
        if len(expanded) != 1:
            raise ValueError("Missing official timeline player details")

        # Real PFL 2026 /game/index groups several *different* incidents
        # in one timeline_card. Each expanded row has its OWN icon and
        # participant(s), e.g. caution + change, goal + caution,
        # goal + change. Parsing the entire card as one icon is incorrect.
        incidents = [
            n for n in _walk(expanded[0])
            if n.tag == "div"
            and {"row", "d-flex", "px-1", "align-items-center"} <= _classes(n)
        ]
        if incidents:
            outer_icons = _outside_expanded_icons(card)
            all_card_icons = set(_icons(card))
            for incident_index, block in enumerate(incidents):
                local = set(_icons(block))
                if len(local) != 1:
                    # Some real cards place the icon in the visual summary
                    # rather than in the popover row. Use that icon only if
                    # there is one distinct visible icon per incident.
                    if local or len(outer_icons) != len(incidents):
                        raise ValueError("Ambiguous official incident icon")
                    icon = outer_icons[incident_index]
                else:
                    icon = next(iter(local))
                if icon not in KNOWN_ICONS:
                    raise ValueError("Unknown official timeline icon: " + icon)
                if icon not in all_card_icons:
                    raise ValueError("Unconfirmed official incident icon")
                names = _leaf_names(block, allowed_names)
                valid = (
                    2 <= len(names) <= 10 and len(names) % 2 == 0
                    if icon == "icon-change" else len(names) == 1
                )
                if not valid or len({_identity_name(n) for n in names}) != len(names):
                    raise ValueError(
                        f"Ambiguous official timeline players at {elapsed}+{extra}: "
                        f"icon={icon}, name_count={len(names)}"
                    )
                found.append({
                    "elapsed": elapsed, "extra": extra,
                    "icon": icon, "names": names,
                })
            continue

        # Legacy grouped-markup case (PFL 16198/16734) whose popover
        # contains one row of incident details rather than individual
        # per-incident wrapper rows. Retain all proven v1-v4 semantics.
        icons = set(_icons(card))
        supported = (
            {"icon-change"}, {"icon-yellow"}, {"icon-ball"},
            {"icon-ball-plus"}, {"icon-red"}, {"icon-autogoal"},
            {"icon-cards"}, {"icon-ball-miss"},
            {"icon-autogoal", "icon-change"},
        )
        if icons not in supported:
            raise ValueError(
                "Unknown official timeline icon: " + ",".join(sorted(icons))[:80]
            )
        names = _leaf_names(expanded[0], allowed_names)
        substitution = icons == {"icon-change"}
        mixed_own_goal_sub = icons == {"icon-autogoal", "icon-change"}
        valid_count = (
            len(names) == 3 if mixed_own_goal_sub else
            (2 <= len(names) <= 10 and len(names) % 2 == 0)
            if substitution else len(names) == 1
        )
        if not valid_count or len({_identity_name(n) for n in names}) != len(names):
            raise ValueError(
                f"Ambiguous official timeline players at {elapsed}+{extra}: "
                f"icon={','.join(sorted(icons))}, name_count={len(names)}"
            )
        if mixed_own_goal_sub:
            found.extend([
                {"elapsed": elapsed, "extra": extra,
                 "icon": "icon-autogoal", "names": names[:1]},
                {"elapsed": elapsed, "extra": extra,
                 "icon": "icon-change", "names": names[1:]},
            ])
        else:
            found.append({
                "elapsed": elapsed, "extra": extra,
                "icon": next(iter(icons)), "names": names,
            })
    return found

def _identity_name(value):
    # Unicode presentation variants are not distinct PFL identities.
    normalized = unicodedata.normalize("NFC", str(value))
    normalized = normalized.replace("’", "'").replace("ʼ", "'")
    return " ".join(normalized.casefold().split())


def match_event_response(link, index_html, lineup_rows):
    """Produce API-compatible events only when official roster proves teams.

    Substitution direction is verified against chronological on-pitch state.
    Printed scores and canonical fixture identity must already be verified by
    match_lineup_response(). Unsupported glyph combinations block promotion.
    """
    if (not verified_finished_link(link) or not isinstance(lineup_rows, list)
            or len(lineup_rows) != 2):
        raise ValueError("Verified PFL fixture and complete XI required")
    # Complete-score proof is checked after all official timeline events.
    # Unknown combinations and unverified glyphs always fail closed.
    if (type(link.match.home_score) is not int
            or type(link.match.away_score) is not int
            or not 0 <= link.match.home_score <= 20
            or not 0 <= link.match.away_score <= 20):
        raise ValueError("Official fixture has invalid final score")

    rosters = []
    playing = []
    benches = []
    for row in lineup_rows:
        starters = [str(p["player"]["name"]) for p in row["startXI"]]
        reserves = [str(p["player"]["name"]) for p in row["substitutes"]]
        xi = {_identity_name(n) for n in starters}
        bench = {_identity_name(n) for n in reserves}
        if (len(xi) != 11 or len(bench) != len(reserves)
                or not bench or xi & bench):
            raise ValueError("Ambiguous official roster")
        roster = {_identity_name(name): name for name in starters + reserves}
        rosters.append(roster)
        playing.append(set(xi))
        benches.append(set(bench))
    rows = []
    seen = set()
    # 16201 repeats the very same 45+1' yellow in the end-of-first-half
    # and beginning-of-second-half visual columns. Only this exact
    # extra-time boundary yellow may occur twice; a third is rejected.
    boundary_seen = {}
    goals = [0, 0]
    warned = set()
    dismissed = set()
    timeline = sorted(_read_timeline(index_html, set().union(*[set(r) for r in rosters])),
                      key=lambda event: (event["elapsed"], event["extra"]))
    for item in timeline:
        # A grouped card contains multiple pairs at the same minute.
        names = item["names"]
        is_sub = item["icon"] == "icon-change"
        groups = (
            [names[i:i+2] for i in range(0, len(names), 2)]
            if is_sub else [names]
        )
        for pair in groups:
            identities = [_identity_name(name) for name in pair]
            candidates = [
                side for side in (0, 1)
                if all(name in rosters[side] for name in identities)
            ]
            if len(candidates) != 1:
                raise ValueError("Timeline player/team identity not unique")
            side = candidates[0]
            key = (item["elapsed"], item["extra"], side, item["icon"], tuple(identities))
            if key in seen:
                # PFL prints 45+xx boundary incidents in BOTH half columns.
                # Most matches permit exactly one repeated first-half caution.
                # Confirmed PFL 16644 repeats 45+10 in extra source columns;
                # permit at most 4 copies of this *same* caution, promote ONE.
                boundary = (
                    item["icon"] == "icon-yellow" and item["elapsed"] == 45
                    and 1 <= item["extra"] <= 20
                )
                maximum = (
                    4 if (link.external_match_id == "16644"
                          and item["extra"] == 10) else 2
                )
                if boundary and boundary_seen.get(key, 1) < maximum:
                    boundary_seen[key] = boundary_seen.get(key, 1) + 1
                    continue
                raise ValueError("Duplicate official timeline event")
            if (side, identities[0]) in dismissed:
                raise ValueError("PFL event player not verified on pitch: dismissed")
            # Crucial: check exact duplicates BEFORE updating pitch state.
            # Otherwise a duplicated substitution could be misclassified as
            # an impossible second substitution and block the whole match.
            if is_sub:
                outgoing, incoming = identities
                if outgoing not in playing[side] or incoming not in benches[side]:
                    raise ValueError("PFL substitution direction not verified")
                playing[side].remove(outgoing)
                playing[side].add(incoming)
                benches[side].remove(incoming)
            elif identities[0] not in playing[side]:
                # Football laws allow cautions for nominated substitutes and
                # substituted-out players. Their identity and team are still
                # strictly verified by the match's *printed* XI+bench.
                # Not allowed for goals, missed penalties, red or second-yellow.
                if item["icon"] != "icon-yellow":
                    raise ValueError("PFL event player not verified on pitch")
            if item["icon"] == "icon-cards":
                if (side, identities[0]) not in warned:
                    raise ValueError("Second yellow dismissal lacks first official yellow")
                playing[side].remove(identities[0])
                dismissed.add((side, identities[0]))
            elif item["icon"] == "icon-red":
                playing[side].remove(identities[0])
                dismissed.add((side, identities[0]))
            seen.add(key)
            if item["icon"] == "icon-yellow":
                warned.add((side, identities[0]))
            own_goal = item["icon"] == "icon-autogoal"
            goal = item["icon"] in ("icon-ball", "icon-ball-plus") or own_goal
            if goal:
                goals[1 - side if own_goal else side] += 1
            rows.append({
                "time": {"elapsed": item["elapsed"], "extra": item["extra"] or None},
                # Native PFL IDs never become API-Football IDs.
                "team": {"id": None, "name": (link.match.home_team.name,
                                               link.match.away_team.name)[side]},
                "player": {"id": None, "name": rosters[side][identities[0]]},
                "assist": {"id": None, "name": rosters[side][identities[1]] if is_sub else None},
                "type": "subst" if is_sub else ("Goal" if goal or item["icon"] == "icon-ball-miss" else "Card"),
                "detail": (
                    "Substitution" if is_sub else
                    ("Missed Penalty" if item["icon"] == "icon-ball-miss" else
                     "Own Goal" if own_goal else
                     "Penalty" if item["icon"] == "icon-ball-plus" else "Normal Goal")
                    if (goal or item["icon"] == "icon-ball-miss") else ("Red Card" if item["icon"] in ("icon-red", "icon-cards") else "Yellow Card")
                ),
                "comments": "Second yellow card" if item["icon"] == "icon-cards" else "",
            })
    if tuple(goals) != (link.match.home_score, link.match.away_score):
        raise ValueError(
            f"Official timeline goals {tuple(goals)} contradict verified"
            f" final score {(link.match.home_score, link.match.away_score)}"
        )
    return rows
