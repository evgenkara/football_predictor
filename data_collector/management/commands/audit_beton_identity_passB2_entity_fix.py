from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError


ROOT = Path("cache/beton_altenar/history")
RAW_DIR = Path(
    "artifacts/odds_beton_identity_v1_2/forensic_api_football_day"
)
OUT_DIR = Path(
    "artifacts/odds_beton_identity_v1_2/passB2_entity_fix"
)
DATES = ("2026-09-30", "2026-10-01")


# ---------------------------------------------------------------------------
# Deterministic source-normalization rules.
#
# These are identity-preserving transformations, not fuzzy aliases:
# - national-team naming variants
# - common provider club prefixes/suffixes
# - women/reserve markers
# - known official short-name forms observed in the forensic universe
# ---------------------------------------------------------------------------

COUNTRY_ALIASES = {
    "korea republic": "south korea",
    "korea rep": "south korea",
    "republic of korea": "south korea",
    "china pr": "china",
    "pr china": "china",
    "united states": "usa",
    "united states of america": "usa",
    "rep of ireland": "ireland",
    "republic of ireland": "ireland",
    "czechia": "czech republic",
    "uae": "united arab emirates",
}

# These are deliberately narrow. Do not turn arbitrary fuzzy matches into
# aliases here. New entries should come from a forensic, exact-time identity
# observation.
TEAM_ALIASES = {
    "ssv jahn regensburg": "regensburg",
    "wsg wattens": "wsg tirol",
    "tsv havelse": "havelse",
    "sc paderborn 07": "paderborn",
    "vfl wolfsburg": "wolfsburg",
    "hb koge": "koge",
    "koge": "koge",
    "oh leuven": "oud heverlee leuven",
    "oud heverlee leuven": "oud heverlee leuven",
    "paris fc": "paris",
    "sint truiden ii": "sint truiden",
    "sint truidense vv b": "sint truiden",
    "roeselare dais el": "roeselare",
    "roeselare daisel": "roeselare",
    "thes sport": "thes sport",
    "hacken goteborg": "hacken",
    "hacken": "hacken",
}

DROP_PREFIXES = {
    "vfl",
    "ssv",
    "tsv",
    "sv",
    "sc",
    "fc",
    "afc",
    "cf",
    "ud",
    "cd",
    "fk",
    "nk",
    "sk",
    "hb",
}

DROP_SUFFIXES = {
    "fc",
    "sc",
    "afc",
    "cf",
    "club",
    "football",
    "soccer",
}


def strip_diacritics(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "")
    return "".join(
        ch for ch in value
        if not unicodedata.combining(ch)
    )


def base_name(value: str) -> str:
    value = strip_diacritics(value)
    value = value.casefold()
    value = value.replace("&", " and ")
    value = re.sub(
        r"\((?:w|women|woman)\)",
        " women ",
        value,
        flags=re.I,
    )
    value = re.sub(r"[.'’`´,_/()\-]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()

    # Provider country aliases can occur inside a team name.
    for source, target in sorted(
        COUNTRY_ALIASES.items(),
        key=lambda item: len(item[0]),
        reverse=True,
    ):
        value = re.sub(
            rf"\b{re.escape(source)}\b",
            target,
            value,
        )

    return re.sub(r"\s+", " ", value).strip()


def identity_parts(value: str) -> tuple[str, str, str]:
    """
    Returns:
      canonical team root,
      age/category marker,
      reserve marker.

    Category is kept separately so U20/W/reserve cannot accidentally
    collapse into the senior men's team.
    """
    value = base_name(value)

    category = ""
    reserve = ""

    if re.search(r"\bu(?:17|18|19|20|21|23)\b", value):
        category = re.search(
            r"\bu(?:17|18|19|20|21|23)\b",
            value,
        ).group(0)
    elif re.search(r"\bwomen\b|\bw\b", value):
        category = "women"

    if re.search(
        r"\bres(?:erve)?\b|\bii\b|\biii\b|\bb\b",
        value,
    ):
        reserve = "reserve"

    value = re.sub(
        r"\bu(?:17|18|19|20|21|23)\b",
        "",
        value,
    )
    value = re.sub(
        r"\bwomen\b|\bw\b",
        "",
        value,
    )
    value = re.sub(
        r"\bres(?:erve)?\b|\bii\b|\biii\b|\bb\b",
        "",
        value,
    )

    value = re.sub(r"\s+", " ", value).strip()

    # Full-string aliases first.
    if value in TEAM_ALIASES:
        value = TEAM_ALIASES[value]

    # Remove harmless provider prefixes only after preserving the raw
    # category markers above.
    tokens = value.split()
    while tokens and tokens[0] in DROP_PREFIXES:
        tokens.pop(0)

    while tokens and tokens[-1] in DROP_SUFFIXES:
        tokens.pop()

    value = " ".join(tokens)

    if value in TEAM_ALIASES:
        value = TEAM_ALIASES[value]

    return value, category, reserve


def deterministic_identity(a: str, b: str) -> tuple[bool, str]:
    ar, ac, av = identity_parts(a)
    br, bc, bv = identity_parts(b)

    if not ar or not br:
        return False, "EMPTY"

    if ac != bc or av != bv:
        return False, "CATEGORY_MISMATCH"

    if ar == br:
        return True, "CANONICAL_EXACT"

    return False, "NONE"


def fuzzy_team_score(a: str, b: str) -> float:
    ar, ac, av = identity_parts(a)
    br, bc, bv = identity_parts(b)

    if not ar or not br:
        return 0.0

    if ac != bc or av != bv:
        return 0.0

    if ar == br:
        return 1.0

    at = set(ar.split())
    bt = set(br.split())

    if at and bt and (at <= bt or bt <= at):
        return 0.94

    jaccard = (
        len(at & bt) / len(at | bt)
        if at and bt else 0.0
    )

    sequence = SequenceMatcher(None, ar, br).ratio()
    return max(jaccard, sequence)


def pair_evidence(
    beton_home: str,
    beton_away: str,
    api_home: str,
    api_away: str,
) -> dict:
    hd = fuzzy_team_score(beton_home, api_home)
    ad = fuzzy_team_score(beton_away, api_away)

    hr = fuzzy_team_score(beton_home, api_away)
    ar = fuzzy_team_score(beton_away, api_home)

    direct = (hd + ad) / 2.0
    swapped = (hr + ar) / 2.0

    if direct >= swapped:
        orientation = "DIRECT"
        best = direct
        margin = direct - swapped
        home_score = hd
        away_score = ad
    else:
        orientation = "SWAPPED"
        best = swapped
        margin = swapped - direct
        home_score = hr
        away_score = ar

    home_exact, home_reason = deterministic_identity(
        beton_home,
        api_home if orientation == "DIRECT" else api_away,
    )
    away_exact, away_reason = deterministic_identity(
        beton_away,
        api_away if orientation == "DIRECT" else api_home,
    )

    deterministic_pair = home_exact and away_exact

    return {
        "score": best,
        "orientation": orientation,
        "orientation_margin": margin,
        "home_score": home_score,
        "away_score": away_score,
        "deterministic_pair": deterministic_pair,
        "home_reason": home_reason,
        "away_reason": away_reason,
    }


def parse_dt(value):
    if not value:
        return None
    return datetime.fromisoformat(
        str(value).replace("Z", "+00:00")
    )


def latest_beton_snapshot(date):
    from data_collector.beton_altenar.parser import (
        BetonAltenarParser,
    )

    candidates = []

    for meta_path in ROOT.rglob("*_tomorrow.meta.json"):
        try:
            meta = json.loads(
                meta_path.read_text(encoding="utf-8")
            )
        except Exception:
            continue

        if meta.get("local_date") != date:
            continue

        payload_path = meta_path.with_name(
            meta_path.name.replace(".meta.json", ".json")
        )

        if payload_path.exists():
            candidates.append(
                (
                    str(meta.get("captured_at") or ""),
                    payload_path,
                )
            )

    if not candidates:
        raise CommandError(
            f"no BETON snapshot for {date}"
        )

    candidates.sort()
    _, payload_path = candidates[-1]

    payload = json.loads(
        payload_path.read_text(encoding="utf-8")
    )

    return (
        payload_path,
        BetonAltenarParser().normalize_response(
            payload
        ).events,
    )


def latest_raw_report(date):
    candidates = []

    for path in RAW_DIR.glob(f"{date}_*.json"):
        try:
            report = json.loads(
                path.read_text(encoding="utf-8")
            )
        except Exception:
            continue

        if report.get("target_date") != date:
            continue

        candidates.append(
            (
                str(
                    report.get("requested_at")
                    or path.name
                ),
                path,
                report,
            )
        )

    if not candidates:
        raise CommandError(
            f"no RAW API report for {date}"
        )

    candidates.sort()
    _, path, report = candidates[-1]

    return path, report


def event_id(event):
    value = getattr(event, "source_event_id", None)
    if value is None:
        value = getattr(event, "event_id", None)
    return str(value)


def run(top: int = 20):
    all_dates = []
    global_counts = {}

    for date in DATES:
        beton_path, events = latest_beton_snapshot(date)
        raw_path, report = latest_raw_report(date)
        fixtures = report.get("fixtures") or []

        rows = []

        for event in events:
            b_home = getattr(event, "home_name", "")
            b_away = getattr(event, "away_name", "")
            b_kickoff = getattr(event, "kickoff", None)

            exact_candidates = []

            for fixture in fixtures:
                a_kickoff = parse_dt(
                    fixture.get("kickoff")
                )

                if (
                    b_kickoff is None
                    or a_kickoff is None
                    or b_kickoff != a_kickoff
                ):
                    continue

                evidence = pair_evidence(
                    b_home,
                    b_away,
                    fixture.get("home_name") or "",
                    fixture.get("away_name") or "",
                )

                exact_candidates.append(
                    {
                        **evidence,
                        "fixture": fixture,
                    }
                )

            exact_candidates.sort(
                key=lambda row: (
                    1 if row["deterministic_pair"] else 0,
                    row["score"],
                    row["orientation_margin"],
                ),
                reverse=True,
            )

            best = (
                exact_candidates[0]
                if exact_candidates
                else None
            )
            second = (
                exact_candidates[1]
                if len(exact_candidates) > 1
                else None
            )

            classification = "NO_EXACT_TIME_CANDIDATE"

            if best is not None:
                if best["deterministic_pair"]:
                    classification = (
                        "DETERMINISTIC_IDENTITY"
                    )
                elif (
                    best["score"] >= 0.70
                    and best["orientation_margin"] >= 0.08
                ):
                    classification = (
                        "FORENSIC_STRONG"
                    )
                elif best["score"] >= 0.60:
                    classification = (
                        "FORENSIC_REVIEW"
                    )
                else:
                    classification = "UNRESOLVED"

            # Conflict warning: a deterministic identity is safe only if
            # another exact-time candidate does not also claim the same
            # BETON pair.
            if (
                classification
                == "DETERMINISTIC_IDENTITY"
                and second is not None
                and second["deterministic_pair"]
            ):
                classification = (
                    "DETERMINISTIC_CONFLICT"
                )

            global_counts[classification] = (
                global_counts.get(classification, 0) + 1
            )

            row = {
                "beton_event_id": event_id(event),
                "beton_home": b_home,
                "beton_away": b_away,
                "beton_kickoff": (
                    b_kickoff.isoformat()
                    if b_kickoff
                    else None
                ),
                "exact_candidate_count": len(
                    exact_candidates
                ),
                "classification": classification,
            }

            if best is not None:
                fixture = best["fixture"]

                row["best"] = {
                    "api_fixture_id": str(
                        fixture.get("api_fixture_id")
                    ),
                    "api_home": fixture.get("home_name"),
                    "api_away": fixture.get("away_name"),
                    "score": round(best["score"], 4),
                    "orientation": best["orientation"],
                    "orientation_margin": round(
                        best["orientation_margin"],
                        4,
                    ),
                    "home_score": round(
                        best["home_score"],
                        4,
                    ),
                    "away_score": round(
                        best["away_score"],
                        4,
                    ),
                    "deterministic_pair":
                        best["deterministic_pair"],
                    "home_reason":
                        best["home_reason"],
                    "away_reason":
                        best["away_reason"],
                }

            rows.append(row)

        all_dates.append(
            {
                "date": date,
                "beton_snapshot": str(beton_path),
                "raw_report": str(raw_path),
                "beton_events": len(events),
                "raw_api_fixtures": len(fixtures),
                "classification_counts": {
                    key: value
                    for key, value in sorted(
                        global_counts.items()
                    )
                },
                "rows": rows,
            }
        )

        print("=" * 110)
        print(
            f"DATE {date} — ENTITY NORMALIZATION FIX"
        )
        print("=" * 110)
        date_counts = {}
        for row in rows:
            key = row["classification"]
            date_counts[key] = date_counts.get(key, 0) + 1

        print(
            "CLASSIFICATION:",
            json.dumps(
                date_counts,
                ensure_ascii=False,
                sort_keys=True,
            ),
        )
        print()

        for wanted in (
            "DETERMINISTIC_IDENTITY",
            "FORENSIC_STRONG",
            "FORENSIC_REVIEW",
            "DETERMINISTIC_CONFLICT",
            "UNRESOLVED",
        ):
            subset = [
                row for row in rows
                if row["classification"] == wanted
            ]

            if not subset:
                continue

            print(
                f"{wanted}: {len(subset)}"
            )

            for row in subset[:top]:
                best = row.get("best") or {}

                print(
                    f'  {row["beton_event_id"]} | '
                    f'{row["beton_home"]} — '
                    f'{row["beton_away"]}'
                )

                if best:
                    print(
                        f'    -> '
                        f'{best.get("api_fixture_id")} | '
                        f'{best.get("api_home")} — '
                        f'{best.get("api_away")} | '
                        f'score={best.get("score")} | '
                        f'ORI={best.get("orientation")} | '
                        f'margin={best.get("orientation_margin")} | '
                        f'deterministic={best.get("deterministic_pair")} | '
                        f'H={best.get("home_reason")} | '
                        f'A={best.get("away_reason")}'
                    )

            print()

    payload = {
        "schema_version":
            "beton_identity_v1_2_passB2_entity_fix_v1",
        "rules": [
            "full RAW API universe, not DB fixture universe",
            "exact kickoff is the first gate",
            "deterministic source-normalization before fuzzy scoring",
            "orientation is explicit",
            "category markers U17/U19/U20/U21/U23/women/reserve are preserved",
            "no database writes",
            "no production resolver changes",
        ],
        "dates": all_dates,
        "global_counts": dict(
            sorted(global_counts.items())
        ),
        "no_database_writes": True,
        "no_production_changes": True,
    }

    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    payload["sha256"] = hashlib.sha256(
        canonical
    ).hexdigest()

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    output_path = (
        OUT_DIR
        / "entity_fix_2026-09-30_2026-10-01.json"
    )

    output_path.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )

    print("=" * 110)
    print("PASS B2 COMPLETE")
    print(
        "GLOBAL:",
        json.dumps(
            dict(sorted(global_counts.items())),
            ensure_ascii=False,
        ),
    )
    print(f"REPORT: {output_path}")
    print("NO DATABASE WRITES")
    print("NO PRODUCTION CHANGES")


class Command(BaseCommand):
    help = (
        "Forensic deterministic entity-normalization audit "
        "over the complete RAW API universe."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--top",
            type=int,
            default=20,
        )

    def handle(self, *args, **options):
        run(options["top"])
