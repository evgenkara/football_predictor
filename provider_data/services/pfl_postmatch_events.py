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

VERSION = "pfl_postmatch_timeline_v4"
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


def _read_timeline(html):
    if not isinstance(html, str) or not 200 <= len(html) <= 1_200_000:
        raise ValueError("Invalid saved PFL index HTML")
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
        icons = {
            cls for node in _walk(card) for cls in _classes(node)
            if cls.startswith("icon-") and cls != "icon-group"
        }
        supported = (
            {"icon-change"}, {"icon-yellow"},
            {"icon-ball"}, {"icon-ball-plus"}, {"icon-red"},
            {"icon-autogoal"}, {"icon-autogoal", "icon-change"},
        )
        if icons not in supported:
            raise ValueError("Unknown official timeline icon: " + ",".join(sorted(icons))[:80])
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
        names = [
            _text(n) for n in _walk(expanded[0])
            if n.tag == "div" and _classes(n) == {"row"}
            and PERSON.fullmatch(_text(n))
        ]
        # Official PFL groups simultaneous substitutions into ONE
        # timeline_card (e.g. two substitutions at 46' or 62' in 16198).
        # Its expanded body holds a chronological series of OUT, IN pairs.
        substitution = icons == {"icon-change"}
        mixed_own_goal_sub = icons == {"icon-autogoal", "icon-change"}
        valid_count = (
            len(names) == 3 if mixed_own_goal_sub else
            (2 <= len(names) <= 10 and len(names) % 2 == 0)
            if substitution else len(names) == 1
        )
        if not valid_count or len(set(_identity_name(n) for n in names)) != len(names):
            raise ValueError(
                f"Ambiguous official timeline players at {elapsed}"
                f"+{extra}: icon={next(iter(icons))}, name_count={len(names)}"
            )
        if mixed_own_goal_sub:
            # Real PFL 16734 at 69': Череватий own goal, then
            # Лященко -> Барановський substitution in the same card.
            # Verify the on-pitch/bench direction independently below.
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
    timeline = sorted(_read_timeline(index_html),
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
            if is_sub:
                outgoing, incoming = identities
                if outgoing not in playing[side] or incoming not in benches[side]:
                    raise ValueError("PFL substitution direction not verified")
                playing[side].remove(outgoing)
                playing[side].add(incoming)
                benches[side].remove(incoming)
            elif identities[0] not in playing[side]:
                raise ValueError("PFL event player not verified on pitch")
            if item["icon"] == "icon-red":
                playing[side].remove(identities[0])
            key = (item["elapsed"], item["extra"], side, item["icon"], tuple(identities))
            if key in seen:
                if (item["icon"] == "icon-yellow" and item["elapsed"] == 45
                        and 1 <= item["extra"] <= 20):
                    boundary_seen[key] = boundary_seen.get(key, 1) + 1
                    if boundary_seen[key] == 2:
                        continue
                raise ValueError("Duplicate official timeline event")
            seen.add(key)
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
                "type": "subst" if is_sub else ("Goal" if goal else "Card"),
                "detail": (
                    "Substitution" if is_sub else
                    ("Own Goal" if own_goal else
                     "Penalty" if item["icon"] == "icon-ball-plus" else "Normal Goal")
                    if goal else ("Red Card" if item["icon"] == "icon-red" else "Yellow Card")
                ),
                "comments": "",
            })
    if tuple(goals) != (link.match.home_score, link.match.away_score):
        raise ValueError(
            f"Official timeline goals {tuple(goals)} contradict verified"
            f" final score {(link.match.home_score, link.match.away_score)}"
        )
    return rows
