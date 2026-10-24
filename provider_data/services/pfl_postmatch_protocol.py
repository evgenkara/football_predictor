"""Strict, zero-HTTP PFL printable postmatch XI reader and identity gate.

A club's season registration is NOT a match XI. The official /game/print/
page exposes two ordered starting elevens, separate reserves and the full-time
score. We publish only when both XIs and the printed score are consistent
with a separately corroborated canonical PFL fixture. Never infer events,
player IDs, positions, pitch coordinates, or unavailable match statistics.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from football.models import Match, Team
from provider_data.models import ProviderEntityLink, ProviderMatchLink
from provider_data.management.commands.collect_pfl_team_rosters import (
    corroborated_team,
)

NAME = r"[А-ЯІЇЄҐЁ][а-яіїєґёА-ЯІЇЄҐЁ'’\-]+"
# Printed PFL match squads contain two- and three-token names, e.g.
# "Сахід Фарук Ікенна" and "Данфака Мамаду Маді" in match 16200.
# Full native player names may contain 4-6 words (e.g. "Да Сілва Кошта
# Віктор Уго" or "Александріно Де Ліма Луїс Жорже").
# A numbered player must end at the next numbered entry or at the end
# of its already bounded starting-XI/bench section. This prevents silent
# 3-word truncation while rejecting unbounded title/footer captures.
PLAYER = re.compile(
    r"(?<![\d./])(\d{1,2})\s+(" + NAME + r"(?:\s+" + NAME +
    r"){1,7})(?=(?:\s+\([КK]\))?\s+\d{1,2}\s+|(?:\s+\([КK]\))?\s*$)"
)
SCORE = re.compile(r"Рахунок\s*(\d{1,2})\s*:\s*(\d{1,2})", re.I)
BENCH = re.compile(r"\bЗапасні\b", re.I)
OFFICIALS = re.compile(r"\bОфіційні представники\b", re.I)
VERSION = "pfl_postmatch_print_v1"


class _PrintTokens(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tokens = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            value = " ".join(data.split())
            if value:
                self.tokens.append(value)


def _players(section, *, starter):
    found = []
    for m in PLAYER.finditer(section):
        number = m.group(1)
        name = " ".join(part for part in m.groups()[1:] if part)
        found.append({
            "player": {
                # PFL identifiers never become API-Football player IDs.
                "id": None, "name": name, "number": int(number),
                "pos": "", "grid": "",
            },
        })
    names = [x["player"]["name"] for x in found]
    shirts = [x["player"]["number"] for x in found]
    if len(names) != len(set(names)) or len(shirts) != len(set(shirts)):
        raise ValueError("Ambiguous official print roster")
    if starter and len(found) != 11:
        raise ValueError("Official print has no complete starting XI")
    if not starter and not 1 <= len(found) <= 15:
        raise ValueError("Official print substitutes incomplete")
    return found


def parse_print_protocol(html):
    """Extract only text-confirmed XI/bench/score; fail closed on layout drift."""
    if not isinstance(html, str) or not 200 <= len(html) <= 1_200_000:
        raise ValueError("Invalid official print HTML size")
    parser = _PrintTokens()
    parser.feed(html)
    text = " ".join(parser.tokens)
    scores = SCORE.findall(text)
    if len(scores) != 1:
        raise ValueError("No unambiguous official print score")
    first = BENCH.search(text)
    if first is None:
        raise ValueError("First reserves heading missing")
    off1 = OFFICIALS.search(text, first.end())
    if off1 is None:
        raise ValueError("First representatives heading missing")
    second = BENCH.search(text, off1.end())
    if second is None:
        raise ValueError("Second reserves heading missing")
    off2 = OFFICIALS.search(text, second.end())
    if off2 is None:
        raise ValueError("Second representatives heading missing")
    xi1 = _players(text[:first.start()], starter=True)
    bench1 = _players(text[first.end():off1.start()], starter=False)
    xi2 = _players(text[off1.end():second.start()], starter=True)
    bench2 = _players(text[second.end():off2.start()], starter=False)
    for starters, subs in ((xi1, bench1), (xi2, bench2)):
        ids = [p["player"]["number"] for p in starters + subs]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate shirt across XI and bench")
    return (int(scores[0][0]), int(scores[0][1])), (
        (xi1, bench1), (xi2, bench2),
    )


def verified_finished_link(link, *, now=None):
    """Independent fixture and two-team proof, not a fuzzy name match."""
    now = now or timezone.now()
    if (
        link.provider.slug != "pfl_official"
        or link.provider.is_enabled
        or not link.is_safe
        or not (link.evidence or {}).get("automated_checks_passed")
        or not str(link.external_match_id).isdigit()
        or not link.source_kickoff
        or link.match.status != "finished"
        or link.match.start_timestamp > now
        or abs((link.source_kickoff - link.match.start_timestamp).total_seconds()) > 300
        or link.source_home_score is None
        or link.source_away_score is None
        or (link.source_home_score, link.source_away_score)
           != (link.match.home_score, link.match.away_score)
        or not str(link.external_home_team_id).isdigit()
        or not str(link.external_away_team_id).isdigit()
    ):
        return False
    team_ct = ContentType.objects.get_for_model(Team)
    for native, canonical in (
        (link.external_home_team_id, link.match.home_team_id),
        (link.external_away_team_id, link.match.away_team_id),
    ):
        mapping = ProviderEntityLink.objects.filter(
            provider=link.provider, entity_type="team",
            canonical_content_type=team_ct,
            canonical_object_id=canonical,
            external_id=native,
            decision="accepted",
        ).first()
        if mapping is None or not corroborated_team(link.provider, mapping):
            return False
    return not ProviderMatchLink.objects.filter(
        provider=link.provider, match=link.match,
    ).exclude(pk=link.pk).exists()


def match_lineup_response(link, html):
    """Ready for existing verified Match Center fallback; no invented player IDs."""
    if not verified_finished_link(link):
        raise ValueError("Unverified or drifted PFL match")
    score, sides = parse_print_protocol(html)
    if score != (link.match.home_score, link.match.away_score):
        raise ValueError("Print score conflicts with verified fixture")
    return [
        {
            "team": {"name": team.name},
            "formation": "", "coach": {"name": ""},
            "startXI": players[0], "substitutes": players[1],
        }
        for team, players in zip(
            (link.match.home_team, link.match.away_team), sides
        )
    ]
