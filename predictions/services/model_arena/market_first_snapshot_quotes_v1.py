"""Read existing immutable API-Football RAW odds receipts without DB writes.

Strict parser: only exact 90-minute goals markets and semantically verified
home-axis Asian handicaps. No generic 'handicap' interpretation or invented
team totals. This complements the intentionally core-only materialized ledger.
"""
from __future__ import annotations

from collections import Counter
from re import fullmatch

from .market_first_full_line_v1 import quarter_line

ONE_X_TWO = {"home": "HOME", "draw": "DRAW", "away": "AWAY"}
DC = {
    "home/draw": "HOME_DRAW", "home or draw": "HOME_DRAW",
    "draw/away": "DRAW_AWAY", "draw or away": "DRAW_AWAY",
    "home/away": "HOME_AWAY", "home or away": "HOME_AWAY",
}
BTTS = {"yes": "YES", "no": "NO"}


def blocks(raw):
    if not isinstance(raw, dict):
        return
    pages = raw.get("pages")
    if not isinstance(pages, list):
        pages = [raw]
    for page in pages:
        if not isinstance(page, dict):
            continue
        response = page.get("response")
        if isinstance(response, dict):
            response = [response]
        if isinstance(response, list):
            for obj in response:
                if isinstance(obj, dict):
                    yield obj
        elif isinstance(page.get("bookmakers"), list):
            yield page


def market_type(bet):
    bid = str(bet.get("id") or "").strip()
    name = " ".join(str(bet.get("name") or "").strip().casefold().split())
    # Restrict bet id to known semantics. Provider ids can be missing.
    if bid == "1" or name in ("match winner", "match winner 1x2", "1x2"):
        return "RESULT_1X2", "NONE"
    if bid == "12" or name == "double chance":
        return "DOUBLE_CHANCE", "NONE"
    if bid == "8" or name in ("both teams score", "both teams to score"):
        return "BTTS", "NONE"
    if bid == "5" or name in ("goals over/under", "goals over under"):
        return "TOTALS", "NONE"
    if bid == "4" or name == "asian handicap":
        return "ASIAN_HANDICAP", "NONE"
    if name in ("home team goals over/under", "home team over/under",
                "home team total goals", "home team total goals over/under"):
        return "TEAM_TOTAL", "HOME"
    if name in ("away team goals over/under", "away team over/under",
                "away team total goals", "away team total goals over/under"):
        return "TEAM_TOTAL", "AWAY"
    return None


def parse_selection(family, raw):
    v = " ".join(str(raw or "").strip().casefold().split())
    if family == "RESULT_1X2":
        side = ONE_X_TWO.get(v)
        return (side, None) if side else None
    if family == "DOUBLE_CHANCE":
        side = DC.get(v)
        return (side, None) if side else None
    if family == "BTTS":
        side = BTTS.get(v)
        return (side, None) if side else None
    if family in ("TOTALS", "TEAM_TOTAL"):
        match = fullmatch(r"(over|under)\s+(\d+(?:\.\d+)?)", v)
        if not match:
            return None
        try:
            line = quarter_line(float(match.group(2)))
        except ValueError:
            return None
        return (match.group(1).upper(), line) if line >= 0 else None
    if family == "ASIAN_HANDICAP":
        match = fullmatch(r"(home|away)\s+([+-]?\d+(?:\.\d+)?)", v)
        if not match:
            return None
        try:
            line = quarter_line(float(match.group(2)))
        except ValueError:
            return None
        # API-Football bet id 4 prints the SAME HOME-axis line on
        # Home and Away values. Never negate when reading AWAY.
        return match.group(1).upper(), line
    return None


def snapshot_quotes(snapshot):
    """snapshot: dict with verified canonical fixture ID, captured and kickoff.

    Skip incomplete markets within a bookmaker. Return rows and reasons.
    source_updated_at may be NULL, in which case immutable receipt
    provenance is preserved and source freshness explicitly unknown.
    """
    quotes, counters = [], Counter()
    if not snapshot.get("available"):
        return quotes, {"not_available": 1}
    for response in blocks(snapshot.get("raw_data")):
        for bookmaker in response.get("bookmakers") or ():
            if not isinstance(bookmaker, dict):
                continue
            name = str(bookmaker.get("name") or bookmaker.get("id") or "").strip()
            if not name:
                continue
            for bet in bookmaker.get("bets") or ():
                if not isinstance(bet, dict):
                    continue
                parsed_market = market_type(bet)
                if not parsed_market:
                    counters["unsupported_bet_type"] += 1
                    continue
                family, scope = parsed_market
                groups = {}
                for entry in bet.get("values") or ():
                    if not isinstance(entry, dict) or entry.get("suspended") is True:
                        continue
                    parsed = parse_selection(family, entry.get("value"))
                    if parsed is None:
                        continue
                    selection, line = parsed
                    try:
                        odds = float(entry.get("odd"))
                    except (ValueError, TypeError):
                        continue
                    if not 1.0 < odds < 300.0:
                        continue
                    by_selection = groups.setdefault(line, {})
                    if selection in by_selection and by_selection[selection] != odds:
                        counters["conflicting_selection"] += 1
                        by_selection.clear()
                        break
                    by_selection[selection] = odds
                for line, sides in groups.items():
                    expected = (
                        set(ONE_X_TWO.values()) if family == "RESULT_1X2" else
                        set(DC.values()) if family == "DOUBLE_CHANCE" else
                        set(BTTS.values()) if family == "BTTS" else
                        {"HOME", "AWAY"} if family == "ASIAN_HANDICAP" else
                        {"OVER", "UNDER"}
                    )
                    if set(sides) != expected:
                        counters["incomplete_bookmaker_market"] += 1
                        continue
                    for side, odds in sides.items():
                        quotes.append({
                            "match_id": snapshot["match_id"],
                            "kickoff_at": snapshot["kickoff"],
                            "market_family": family, "selection": side,
                            "line": line, "team_scope": scope, "decimal_odds": odds,
                            "bookmaker": name, "provider": "api_football",
                            "captured_at": snapshot["captured_at"],
                            "source_updated_at": snapshot.get("source_updated_at"),
                            "source_snapshot_key": f"api_football:{snapshot['id']}",
                        })
    return quotes, dict(counters)
