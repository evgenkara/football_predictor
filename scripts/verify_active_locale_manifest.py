#!/usr/bin/env python3
"""Validate reviewed club identities against saved active-match export, offline."""
import gzip
import json
import re
import sys
from pathlib import Path


def load(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def verify(source, manifest):
    if source.get("version") != 1 or manifest.get("version") != 1:
        raise ValueError("Unsupported catalog/export version")
    active = {int(x["team_id"]): x for x in source["priority_teams"]}
    if len(active) != len(source["priority_teams"]):
        raise ValueError("Duplicate active Team.id")
    reviewed = {}
    for row in manifest["teams"]:
        team_id = row["team_id"]
        if team_id in reviewed:
            raise ValueError(f"Duplicate reviewed Team.id {team_id}")
        reviewed[team_id] = row

    verified = []
    for team_id, row in sorted(reviewed.items()):
        native_id = row.get("verified_provider_ids", {}).get("api_football")
        if not native_id:
            continue
        item = active.get(team_id)
        if item is None:
            raise ValueError(f"Provider-linked Team.id not in active export: {team_id}")
        expected = (row["canonical_name"], row.get("country_code") or "",
                    row.get("gender") or "", str(native_id))
        actual = (item["canonical_name"], item.get("country_code") or "",
                  item.get("gender") or "",
                  str(item.get("verified_provider_ids", {}).get("api_football") or ""))
        if expected != actual:
            raise ValueError(f"Team identity drift {team_id}: {expected!r} vs {actual!r}")
        for lang in ("ru", "uk", "en"):
            if not isinstance(row.get(lang), str) or not row[lang].strip():
                raise ValueError(f"Incomplete locale {team_id}: {lang}")
        if re.search(r"(?: W| Women| Ladies| W U\\d\\d)$", row["canonical_name"]):
            if not (row["ru"].endswith(" Ж") and row["uk"].endswith(" Ж")):
                raise ValueError(f"Bad female suffix: {team_id}")
        verified.append(team_id)
    if len(verified) < 240:
        raise ValueError(f"Insufficient provider-linked coverage {len(verified)}/240")
    covered = sum(
        1 for team_id, row in reviewed.items()
        if team_id in active
        and row["canonical_name"].casefold() == active[team_id]["canonical_name"].casefold()
    )
    return {
        "verified_api_football": len(verified),
        "reviewed_manifest": len(reviewed),
        "active_identity_matches": covered,
        "active_teams": len(active),
        "fixtures": source["summary"]["fixtures"],
        "http": 0,
        "db_writes": 0,
    }


def main():
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python scripts/verify_active_locale_manifest.py ACTIVE.json.gz MANIFEST.json")
    report = verify(load(Path(sys.argv[1])), load(Path(sys.argv[2])))
    print("MAGICSCORE ACTIVE LOCALE IDENTITIES: PASS", json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
