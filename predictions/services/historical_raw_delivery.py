"""Offline, bounded selection helpers for the canonical Match Center RAW backlog.

No HTTP, and no database writes. Existing Product Sync v5 handles transport.
"""

MAX_MATCHES = 20
MAX_SCAN = 200
MAX_PACKET_BYTES = 8 * 1024 * 1024


def take_prefix(rows, after_id, match_limit):
    """Group a PK-ordered stream without skipping an unselected fixture.

    Returns (IDs, through_raw_pk, consumed_row_count). Repeated match IDs
    within the consumed prefix do not count towards the match limit.
    """
    if type(after_id) is not int or after_id < 0:
        raise ValueError("after_id must be a nonnegative integer")
    if type(match_limit) is not int or not 1 <= match_limit <= MAX_MATCHES:
        raise ValueError("match_limit out of bounds")
    selected, seen, through, scanned = [], set(), after_id, 0
    for pk, match_id in rows:
        if type(pk) is not int or pk <= through or type(match_id) is not int or match_id <= 0:
            raise ValueError("invalid or unordered RAW cursor row")
        if match_id not in seen and len(selected) >= match_limit:
            break
        if match_id not in seen:
            selected.append(match_id)
            seen.add(match_id)
        through = pk
        scanned += 1
    return selected, through, scanned


def only_nonempty_response(rows):
    """Require actual list content; keep 0 scores and valid empty stats values."""
    return [row for row in rows if isinstance(row.get("data"), dict)
            and isinstance(row["data"].get("response"), list)
            and bool(row["data"]["response"])]


def guard_packet(packet, ids):
    """Fail closed if manual delta accidentally includes mutable unrelated data."""
    if packet.get("schema_version") != 5 or packet.get("kind") != "live_delta_v1":
        raise ValueError("expected Product Sync schema v5 live_delta_v1")
    sections = packet.get("sections")
    if not isinstance(sections, dict):
        raise ValueError("missing packet sections")
    if set(row["id"] for row in sections["football.Match"]["rows"]) != set(ids):
        raise ValueError("unexpected match dependencies")
    if any(row["match_id"] not in ids for row in sections["football.RawMatchData"]["rows"]):
        raise ValueError("extraneous raw match")
    if any(row["data_type"] not in {"fixture", "event", "statistics", "lineups", "players"}
           for row in sections["football.RawMatchData"]["rows"]):
        raise ValueError("unexpected raw type")
    if not sections["football.RawMatchData"]["rows"]:
        raise ValueError("no useful RAW content")
    for label, section in sections.items():
        if (label.startswith("predictions.") or label in
                {"football.TournamentStandings", "web.LiveClock"}) and section.get("rows"):
            raise ValueError("history must not modify predictions/standings/live")
    return True
