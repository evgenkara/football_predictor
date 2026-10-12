#!/usr/bin/env python3
"""
PASS B — CORE ENTITY JOIN FORENSIC

Read-only forensic experiment.
- Uses the frozen exact-time universe artifact.
- Loads the frozen API-Football contexts used for each target date.
- Does NOT use production resolver code.
- Does NOT write to the database.
- Does NOT promote mappings.
- First proves entity signal on every exact-time candidate edge.
- Assignment is intentionally NOT performed in this pass.

The important output is the distribution of deterministic entity relations:
  CORE_EXACT
  PREFIX_ABBREV
  CONTAINMENT
  INITIALS
  OVERLAP
  FUZZY
  NONE

This is diagnostic evidence, not a production identity decision.
"""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path


ROOT = Path("artifacts/odds_beton_identity_v1_2")
DEFAULT_ARTIFACT = (
    ROOT / "universe_join"
    / "exact_time_universe_join_2026-09-30_2026-10-01.json"
)
DEFAULT_OUT = (
    ROOT / "passB"
    / "passB_core_entity_2026-09-30_2026-10-01.json"
)

# Formal club/team designators. These are intentionally conservative.
SINGLE_DESIGNATORS = {
    "fc", "cf", "sc", "ac", "afc", "cfc", "fbc",
    "cd", "ad", "ud", "uc", "club",
}

PAIR_DESIGNATORS = {
    ("c", "d"),
    ("a", "d"),
    ("s", "c"),
    ("a", "c"),
    ("u", "d"),
    ("u", "c"),
    ("f", "c"),
    ("c", "f"),
}

# Optional descriptive words. They are NOT deleted from the strict form.
# They are only used to build a secondary "descriptor core".
DESCRIPTORS = {
    "municipal",
    "deportivo",
    "deportiva",
    "association",
    "associacion",
    "asociacion",
    "club",
}

COUNTRY_ALIASES = {
    "rep of ireland": "ireland",
    "republic of ireland": "ireland",
    "usa": "united states",
    "u s a": "united states",
    "us": "united states",
    "u s virgin islands": "us virgin islands",
    "us virgin islands": "us virgin islands",
    "u s virgin islands": "us virgin islands",
    "saint martin": "saint martin",
    "saint martin": "saint martin",
    "czechia": "czech republic",
    "turkiye": "turkey",
}


def parse_dt(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def deaccent(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def basic_tokens(name: str) -> list[str]:
    s = deaccent(str(name or "")).lower()
    s = s.replace("&", " and ")
    s = s.replace("’", "'")
    # Keep letters/numbers; punctuation becomes a separator.
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return [x for x in s.split() if x]


def remove_pair_designators(tokens: list[str]) -> list[str]:
    out = list(tokens)
    changed = True
    while changed and len(out) >= 3:
        changed = False
        pair = tuple(out[:2])
        if pair in PAIR_DESIGNATORS:
            out = out[2:]
            changed = True
    return out


def strict_core(tokens: list[str]) -> tuple[str, ...]:
    tokens = remove_pair_designators(tokens)
    return tuple(
        token for token in tokens
        if token not in SINGLE_DESIGNATORS
    )


def descriptor_core(tokens: list[str]) -> tuple[str, ...]:
    tokens = list(strict_core(tokens))
    return tuple(token for token in tokens if token not in DESCRIPTORS)


def initials(tokens: tuple[str, ...]) -> str:
    return "".join(token[0] for token in tokens if token)


def alias_key(tokens: tuple[str, ...]) -> tuple[str, ...]:
    text = " ".join(tokens)
    canonical = COUNTRY_ALIASES.get(text, text)
    return tuple(canonical.split())


def name_forms(name: str) -> dict:
    raw = basic_tokens(name)
    strict = strict_core(raw)
    desc = descriptor_core(raw)
    alias = alias_key(desc)

    prefix_core = None
    if len(strict) >= 2:
        first = strict[0]
        # Short leading token is treated only as a possible abbreviation.
        if 1 <= len(first) <= 4:
            prefix_core = tuple(strict[1:])

    return {
        "raw_tokens": tuple(raw),
        "strict": strict,
        "descriptor": desc,
        "alias": alias,
        "initials": initials(desc),
        "prefix_core": prefix_core,
        "compact": "".join(desc),
    }


def jaccard(a: tuple[str, ...], b: tuple[str, ...]) -> float:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 1.0
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def containment(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return False
    return sa <= sb or sb <= sa


def acronym_match(a: dict, b: dict) -> bool:
    ai = a["initials"]
    bi = b["initials"]
    if not ai or not bi:
        return False

    # PSG <-> Paris Saint Germain
    if len(a["descriptor"]) == 1 and a["descriptor"][0] == bi:
        return True
    if len(b["descriptor"]) == 1 and b["descriptor"][0] == ai:
        return True

    return False


RELATION_RANK = {
    "NONE": 0,
    "FUZZY": 1,
    "OVERLAP": 2,
    "INITIALS": 3,
    "CONTAINMENT": 4,
    "PREFIX_ABBREV": 4,
    "CORE_EXACT": 5,
    "ALIAS_EXACT": 5,
}


def side_relation(beton_name: str, api_name: str) -> dict:
    a = name_forms(beton_name)
    b = name_forms(api_name)

    if a["alias"] == b["alias"] and a["alias"]:
        relation = "ALIAS_EXACT"
    elif a["descriptor"] == b["descriptor"] and a["descriptor"]:
        relation = "CORE_EXACT"
    elif (
        a["prefix_core"] is not None
        and a["prefix_core"] == b["descriptor"]
    ) or (
        b["prefix_core"] is not None
        and b["prefix_core"] == a["descriptor"]
    ):
        relation = "PREFIX_ABBREV"
    elif containment(a["descriptor"], b["descriptor"]):
        relation = "CONTAINMENT"
    elif acronym_match(a, b):
        relation = "INITIALS"
    else:
        jac = jaccard(a["descriptor"], b["descriptor"])
        compact_ratio = SequenceMatcher(
            None, a["compact"], b["compact"]
        ).ratio()
        if jac >= 0.5 or compact_ratio >= 0.72:
            relation = "OVERLAP"
        elif compact_ratio >= 0.55:
            relation = "FUZZY"
        else:
            relation = "NONE"

    jac = jaccard(a["descriptor"], b["descriptor"])
    compact_ratio = SequenceMatcher(
        None, a["compact"], b["compact"]
    ).ratio()

    return {
        "relation": relation,
        "rank": RELATION_RANK[relation],
        "beton_tokens": list(a["descriptor"]),
        "api_tokens": list(b["descriptor"]),
        "beton_strict": list(a["strict"]),
        "api_strict": list(b["strict"]),
        "beton_initials": a["initials"],
        "api_initials": b["initials"],
        "jaccard": round(jac, 4),
        "compact_ratio": round(compact_ratio, 4),
    }


def pair_evidence(
    beton_home: str,
    beton_away: str,
    api_home: str,
    api_away: str,
) -> dict:
    direct_home = side_relation(beton_home, api_home)
    direct_away = side_relation(beton_away, api_away)

    reverse_home = side_relation(beton_home, api_away)
    reverse_away = side_relation(beton_away, api_home)

    def orient_score(h, a):
        return (
            min(h["rank"], a["rank"]),
            h["rank"] + a["rank"],
            h["jaccard"] + a["jaccard"],
            h["compact_ratio"] + a["compact_ratio"],
        )

    direct_key = orient_score(direct_home, direct_away)
    reverse_key = orient_score(reverse_home, reverse_away)

    if reverse_key > direct_key:
        orientation = "SWAPPED"
        home_ev, away_ev = reverse_home, reverse_away
        key = reverse_key
    else:
        orientation = "DIRECT"
        home_ev, away_ev = direct_home, direct_away
        key = direct_key

    return {
        "orientation": orientation,
        "home_relation": home_ev["relation"],
        "away_relation": away_ev["relation"],
        "home_rank": home_ev["rank"],
        "away_rank": away_ev["rank"],
        "pair_rank": key[0],
        "pair_relation": (
            "CORE_EXACT"
            if key[0] == 5
            else "STRONG"
            if key[0] >= 4
            else "SIGNAL"
            if key[0] >= 3
            else "WEAK"
            if key[0] >= 1
            else "NONE"
        ),
        "home_jaccard": home_ev["jaccard"],
        "away_jaccard": away_ev["jaccard"],
        "home_compact_ratio": home_ev["compact_ratio"],
        "away_compact_ratio": away_ev["compact_ratio"],
        "home_evidence": home_ev,
        "away_evidence": away_ev,
    }


def first_value(row: dict, keys):
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return None


def nested_name(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return first_value(value, ("name", "short_name", "shortName"))
    return None


def extract_fixture(row: dict) -> dict | None:
    fixture_id = first_value(
        row,
        ("api_fixture_id", "fixture_id", "fixtureId", "id"),
    )
    # Magicscore frozen API-context schema:
    # canonical_home_name / canonical_away_name
    # kickoff_utc
    # api_league_name / api_country_name
    # api_fixture_id
    home = first_value(
        row,
        (
            "canonical_home_name",
            "api_home_name",
            "raw_home_name",
            "api_home",
            "home_name",
            "home",
            "home_team",
        ),
    )
    away = first_value(
        row,
        (
            "canonical_away_name",
            "api_away_name",
            "raw_away_name",
            "api_away",
            "away_name",
            "away",
            "away_team",
        ),
    )

    home = nested_name(home)
    away = nested_name(away)

    if home is None:
        teams = row.get("teams")
        if isinstance(teams, dict):
            home = nested_name(teams.get("home"))
            away = nested_name(teams.get("away"))

    kickoff = first_value(
        row,
        (
            "kickoff_utc",
            "kickoff",
            "date",
            "start_time",
            "startDate",
        ),
    )

    league = first_value(
        row,
        (
            "api_league_name",
            "canonical_league_name",
            "api_league",
            "league_name",
            "league",
            "competition_name",
        ),
    )
    league = nested_name(league)

    country = first_value(
        row,
        (
            "api_country_name",
            "country_name",
            "api_country",
            "country",
        ),
    )
    country = nested_name(country)

    if fixture_id is None:
        return None

    return {
        "api_fixture_id": str(fixture_id),
        "api_home": str(home or ""),
        "api_away": str(away or ""),
        "kickoff": str(kickoff or ""),
        "api_league": str(league or ""),
        "api_country": str(country or ""),
    }


def load_contexts(target_date: str):
    contexts = []

    for path in Path("cache/beton_altenar/history").rglob(
        "*.api_context.json"
    ):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue

        if payload.get("local_date") != target_date:
            continue

        captured = (
            payload.get("manifest_captured_at")
            or payload.get("created_at")
            or ""
        )
        contexts.append((str(captured), path, payload))

    contexts.sort(key=lambda x: x[0])
    return contexts


def select_context(target_date: str, expected_count: int):
    contexts = load_contexts(target_date)
    if not contexts:
        raise RuntimeError(
            f"No API context found for local_date={target_date}"
        )

    # Prefer the latest frozen context with the expected fixture count.
    matching = [
        item for item in contexts
        if len(item[2].get("fixtures", [])) == expected_count
    ]
    if matching:
        return matching[-1]

    return contexts[-1]


def load_fixture_map(target_date: str, expected_count: int):
    captured, path, payload = select_context(
        target_date, expected_count
    )

    fixtures = {}
    for raw in payload.get("fixtures", []):
        fixture = extract_fixture(raw)
        if fixture:
            fixtures[fixture["api_fixture_id"]] = fixture

    return {
        "path": str(path),
        "captured_at": captured,
        "fixture_count": len(fixtures),
        "fixtures": fixtures,
    }


def candidate_fallback(row: dict, candidate_id: str):
    for key in ("best", "second"):
        item = row.get(key)
        if not isinstance(item, dict):
            continue
        if str(item.get("api_fixture_id")) != str(candidate_id):
            continue
        return {
            "api_fixture_id": str(candidate_id),
            "api_home": str(item.get("api_home") or ""),
            "api_away": str(item.get("api_away") or ""),
            "kickoff": str(item.get("kickoff") or ""),
            "api_league": str(item.get("api_league") or ""),
            "api_country": str(item.get("api_country") or ""),
        }
    return None


def analyze_case(case: dict) -> dict:
    target_date = case["date"]
    api_info = load_fixture_map(
        target_date,
        int(case["api_fixtures"]),
    )
    fixtures = api_info["fixtures"]

    rows_out = []
    relation_counts = Counter()
    side_counts = Counter()
    pair_counts = Counter()
    candidate_edges = 0
    missing_candidate_fixtures = 0

    for row in case.get("rows", []):
        beton_event_id = str(row["beton_event_id"])
        candidate_ids = [
            str(x) for x in row.get("candidate_ids", [])
        ]

        candidates = []

        for candidate_id in candidate_ids:
            fixture = fixtures.get(candidate_id)
            if fixture is None:
                fixture = candidate_fallback(row, candidate_id)

            if fixture is None:
                missing_candidate_fixtures += 1
                continue

            evidence = pair_evidence(
                row["beton_home"],
                row["beton_away"],
                fixture["api_home"],
                fixture["api_away"],
            )

            candidate_edges += 1
            pair_counts[evidence["pair_relation"]] += 1
            side_counts[evidence["home_relation"]] += 1
            side_counts[evidence["away_relation"]] += 1

            candidates.append({
                "api_fixture_id": candidate_id,
                "api_home": fixture["api_home"],
                "api_away": fixture["api_away"],
                "api_league": fixture["api_league"],
                "api_country": fixture["api_country"],
                **evidence,
            })

        candidates.sort(
            key=lambda c: (
                c["pair_rank"],
                c["home_rank"] + c["away_rank"],
                c["home_jaccard"] + c["away_jaccard"],
                c["home_compact_ratio"] + c["away_compact_ratio"],
            ),
            reverse=True,
        )

        best = candidates[0] if candidates else None
        second = candidates[1] if len(candidates) > 1 else None

        legacy_best = row.get("best") or {}
        legacy_assigned = None

        assignments = case.get("assignments") or {}
        if beton_event_id in assignments:
            legacy_assigned = assignments[beton_event_id]

        result = {
            "beton_event_id": beton_event_id,
            "beton_home": row["beton_home"],
            "beton_away": row["beton_away"],
            "beton_kickoff": row["beton_kickoff"],
            "beton_league": row.get("beton_league"),
            "beton_country": row.get("beton_country"),
            "exact_api_candidate_count": row.get(
                "exact_api_candidate_count"
            ),
            "candidate_edges_loaded": len(candidates),
            "best_core": best,
            "second_core": second,
            "legacy_best": {
                "api_fixture_id": legacy_best.get("api_fixture_id"),
                "pair_score": legacy_best.get("pair_score"),
                "api_home": legacy_best.get("api_home"),
                "api_away": legacy_best.get("api_away"),
            },
            "legacy_assignment": legacy_assigned,
        }

        if best:
            relation_counts[best["pair_relation"]] += 1

        rows_out.append(result)

    return {
        "date": target_date,
        "api_context": {
            "path": api_info["path"],
            "captured_at": api_info["captured_at"],
            "fixture_count": api_info["fixture_count"],
        },
        "summary": {
            "beton_events": len(rows_out),
            "api_fixtures": case["api_fixtures"],
            "candidate_edges": candidate_edges,
            "missing_candidate_fixtures": missing_candidate_fixtures,
            "best_pair_relation": dict(
                sorted(relation_counts.items())
            ),
            "all_candidate_pair_relations": dict(
                sorted(pair_counts.items())
            ),
            "all_side_relations": dict(
                sorted(side_counts.items())
            ),
        },
        "rows": rows_out,
    }


def print_case(case_result: dict, top: int):
    s = case_result["summary"]

    print()
    print("=" * 118)
    print(
        f"DATE {case_result['date']} — CORE ENTITY SIGNAL"
    )
    print("=" * 118)
    print(
        f"BETON events: {s['beton_events']} | "
        f"API fixtures: {s['api_fixtures']} | "
        f"candidate edges: {s['candidate_edges']}"
    )
    print(
        "BEST PAIR RELATIONS:",
        json.dumps(s["best_pair_relation"], ensure_ascii=False),
    )
    print(
        "ALL EDGE RELATIONS:",
        json.dumps(
            s["all_candidate_pair_relations"],
            ensure_ascii=False,
        ),
    )

    rows = case_result["rows"]

    strong = [
        r for r in rows
        if r["best_core"]
        and r["best_core"]["pair_rank"] >= 4
    ]

    print()
    print(
        f"CORE STRONG/EXACT EVENTS: {len(strong)}"
    )
    print("-" * 118)

    for r in strong[:top]:
        b = r["best_core"]
        print(
            f"{r['beton_event_id']} | "
            f"{r['beton_home']} — {r['beton_away']}"
        )
        print(
            f"    -> {b['api_fixture_id']} | "
            f"{b['api_home']} — {b['api_away']} | "
            f"{b['pair_relation']} | "
            f"H={b['home_relation']} A={b['away_relation']} | "
            f"ORI={b['orientation']}"
        )
        print(
            f"    legacy="
            f"{r['legacy_best'].get('api_fixture_id')} "
            f"score={r['legacy_best'].get('pair_score')}"
        )

    print()
    print("WEAKEST EVENTS WITH A CANDIDATE")
    print("-" * 118)

    weak = [
        r for r in rows
        if r["best_core"]
    ]
    weak.sort(
        key=lambda r: (
            r["best_core"]["pair_rank"],
            r["best_core"]["home_jaccard"]
            + r["best_core"]["away_jaccard"],
        )
    )

    for r in weak[:top]:
        b = r["best_core"]
        print(
            f"{r['beton_event_id']} | "
            f"{r['beton_home']} — {r['beton_away']}"
        )
        print(
            f"    -> {b['api_fixture_id']} | "
            f"{b['api_home']} — {b['api_away']} | "
            f"{b['pair_relation']} | "
            f"H={b['home_relation']} A={b['away_relation']}"
        )


try:
    from django.core.management.base import BaseCommand
except Exception:
    BaseCommand = None


if BaseCommand is not None:
    class Command(BaseCommand):
        help = "PASS B forensic core entity join; no DB writes."

        def add_arguments(self, parser):
            parser.add_argument("--artifact", default=str(DEFAULT_ARTIFACT))
            parser.add_argument("--out", default=str(DEFAULT_OUT))
            parser.add_argument("--top", type=int, default=25)

        def handle(self, *args, **options):
            run_experiment(
                artifact=options["artifact"],
                out=options["out"],
                top=options["top"],
            )


def run_experiment(artifact, out, top=25):
    artifact = Path(artifact)
    if not artifact.exists():
        raise SystemExit(f"Missing artifact: {artifact}")

    payload = json.loads(
        artifact.read_text(encoding="utf-8")
    )

    print("=" * 118)
    print("BETON ↔ API-FOOTBALL — PASS B CORE ENTITY JOIN")
    print("=" * 118)
    print("RULE 1: exact kickoff universe comes from frozen artifact")
    print("RULE 2: every exact-time candidate edge is inspected")
    print("RULE 3: entity evidence is independent of production resolver")
    print("RULE 4: no database writes")
    print("RULE 5: no mappings promoted")
    print("RULE 6: NO GLOBAL ASSIGNMENT IN THIS PASS")
    print()

    cases_out = []

    for case in payload.get("cases", []):
        result = analyze_case(case)
        cases_out.append(result)
        print_case(result, top)

    report = {
        "schema_version": "odds_beton_identity_v1_2_passB_core_entity",
        "artifact": str(artifact),
        "no_database_writes": True,
        "no_production_resolver": True,
        "assignment_performed": False,
        "cases": cases_out,
    }

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    print()
    print("=" * 118)
    print("PASS B COMPLETE")
    print("=" * 118)
    print("REPORT:", out)
    print("NO DATABASE WRITES")
    print("NO MAPPINGS PROMOTED")
    print("NO GLOBAL ASSIGNMENT")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifact", default=str(DEFAULT_ARTIFACT))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--top", type=int, default=25)
    args = parser.parse_args()
    run_experiment(args.artifact, args.out, args.top)


if __name__ == "__main__":
    main()
