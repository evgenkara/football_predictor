from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

try:
    from django.core.management.base import BaseCommand
except Exception:
    BaseCommand = None


ROOT = Path("cache/beton_altenar/history")
RAW_DIR = Path(
    "artifacts/odds_beton_identity_v1_2/forensic_api_football_day"
)
OUT_DIR = Path(
    "artifacts/odds_beton_identity_v1_2/passB1_universe_integrity"
)
DATES = ("2026-09-30", "2026-10-01")

STOP = {
    "fc", "sc", "afc", "cf", "club", "football", "soccer", "the",
    "de", "cd", "ud", "sv", "vfl", "fk", "calcio",
    "women", "woman", "w", "res", "reserve", "ii", "iii",
}


def norm(value):
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(
        ch for ch in value
        if not unicodedata.combining(ch)
    )
    value = value.casefold()
    value = value.replace("&", " and ")
    value = re.sub(r"[.'’`´,_/()\-]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def tokens(value):
    return [
        token
        for token in norm(value).split()
        if token not in STOP
    ]


def team_score(a, b):
    na = norm(a)
    nb = norm(b)

    if not na or not nb:
        return 0.0, "NONE"

    if na == nb:
        return 1.0, "EXACT"

    ta = set(tokens(a))
    tb = set(tokens(b))

    if ta and tb and (ta <= tb or tb <= ta):
        return 0.94, "CONTAINMENT"

    jaccard = (
        len(ta & tb) / len(ta | tb)
        if ta and tb
        else 0.0
    )
    sequence = SequenceMatcher(None, na, nb).ratio()

    score = max(jaccard, sequence)

    if score >= 0.86:
        return score, "STRONG"
    if score >= 0.72:
        return score, "WEAK"

    return score, "NONE"


def pair_score(b_home, b_away, a_home, a_away):
    home_direct, _ = team_score(b_home, a_home)
    away_direct, _ = team_score(b_away, a_away)
    direct = (home_direct + away_direct) / 2.0

    home_reverse, _ = team_score(b_home, a_away)
    away_reverse, _ = team_score(b_away, a_home)
    reverse = (home_reverse + away_reverse) / 2.0

    if direct >= reverse:
        return direct, "DIRECT", direct, reverse

    return reverse, "SWAPPED", direct, reverse


def parse_dt(value):
    if not value:
        return None

    try:
        return datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )
    except Exception:
        return None


def load_beton_events(date):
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
        raise RuntimeError(
            f"no BETON snapshot found for {date}"
        )

    candidates.sort()
    _, payload_path = candidates[-1]

    payload = json.loads(
        payload_path.read_text(encoding="utf-8")
    )

    parsed = BetonAltenarParser().normalize_response(payload)

    return payload_path, parsed.events


def load_passb_none_ids(date):
    report_path = Path(
        "artifacts/odds_beton_identity_v1_2/passB/"
        "passB_core_entity_2026-09-30_2026-10-01.json"
    )

    if not report_path.exists():
        return set()

    try:
        report = json.loads(
            report_path.read_text(encoding="utf-8")
        )
    except Exception:
        return set()

    found = set()

    def walk(value):
        if isinstance(value, dict):
            event_id_value = (
                value.get("beton_event_id")
                or value.get("event_id")
                or value.get("source_event_id")
            )
            relation = (
                value.get("relation")
                or value.get("best_relation")
                or value.get("classification")
                or value.get("entity_class")
            )

            if (
                event_id_value is not None
                and isinstance(relation, str)
                and relation.upper() == "NONE"
            ):
                found.add(str(event_id_value))

            for child in value.values():
                walk(child)

        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(report)
    return found


def load_raw_report(date):
    candidates = []

    for report_path in RAW_DIR.glob(f"{date}_*.json"):
        try:
            report = json.loads(
                report_path.read_text(encoding="utf-8")
            )
        except Exception:
            continue

        if report.get("target_date") != date:
            continue

        candidates.append(
            (
                str(report.get("requested_at") or ""),
                report_path,
                report,
            )
        )

    if not candidates:
        raise RuntimeError(
            f"no RAW API forensic report found for {date}"
        )

    candidates.sort(key=lambda row: row[0])
    _, report_path, report = candidates[-1]

    return report_path, report


def event_id(event):
    for attr in (
        "source_event_id",
        "event_id",
        "id",
    ):
        value = getattr(event, attr, None)
        if value is not None:
            return str(value)

    raise RuntimeError("BETON event id missing")


def event_home(event):
    return getattr(event, "home_name", None)


def event_away(event):
    return getattr(event, "away_name", None)


def event_kickoff(event):
    return getattr(event, "kickoff", None)


def run_audit(top=10):
    cases = []

    for date in DATES:
        beton_path, events = load_beton_events(date)
        raw_path, raw_report = load_raw_report(date)

        fixtures = raw_report.get("fixtures") or []
        passb_none_ids = load_passb_none_ids(date)

        rows = []
        counts = {}

        for event in events:
            b_home = event_home(event)
            b_away = event_away(event)
            b_kickoff = event_kickoff(event)

            candidates = []

            for fixture in fixtures:
                score, orientation, direct, reverse = pair_score(
                    b_home,
                    b_away,
                    fixture.get("home_name"),
                    fixture.get("away_name"),
                )

                api_kickoff = parse_dt(
                    fixture.get("kickoff")
                )

                exact_time = (
                    b_kickoff is not None
                    and api_kickoff is not None
                    and b_kickoff == api_kickoff
                )

                delta_seconds = None

                if (
                    b_kickoff is not None
                    and api_kickoff is not None
                ):
                    delta_seconds = (
                        api_kickoff - b_kickoff
                    ).total_seconds()

                candidates.append(
                    {
                        "score": score,
                        "orientation": orientation,
                        "direct_score": direct,
                        "reverse_score": reverse,
                        "exact_time": exact_time,
                        "delta_seconds": delta_seconds,
                        "fixture": fixture,
                    }
                )

            candidates.sort(
                key=lambda row: (
                    row["score"],
                    1 if row["exact_time"] else 0,
                ),
                reverse=True,
            )

            strong = [
                row
                for row in candidates
                if row["score"] >= 0.86
            ]

            exact_strong = [
                row
                for row in strong
                if row["exact_time"]
            ]

            if exact_strong:
                classification = "TEAM_MATCH_EXACT_TIME"
                chosen = exact_strong[0]
            elif strong:
                classification = "TEAM_MATCH_TIME_MISMATCH"
                chosen = strong[0]
            else:
                classification = "NO_TEAM_MATCH"
                chosen = (
                    candidates[0]
                    if candidates
                    else None
                )

            counts[classification] = (
                counts.get(classification, 0) + 1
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
                "classification": classification,
                "passB_best_relation": (
                    "NONE"
                    if event_id(event) in passb_none_ids
                    else None
                ),
                "passB_none": (
                    event_id(event) in passb_none_ids
                ),
                "strong_raw_count": len(strong),
                "exact_strong_count": len(exact_strong),
                "best_raw": None,
                "best_exact_time_raw": None,
            }

            if chosen is not None:
                fixture = chosen["fixture"]

                row["best_raw"] = {
                    "api_fixture_id": str(
                        fixture.get("api_fixture_id")
                    ),
                    "api_home": fixture.get("home_name"),
                    "api_away": fixture.get("away_name"),
                    "api_kickoff": fixture.get("kickoff"),
                    "delta_seconds": chosen["delta_seconds"],
                    "score": round(chosen["score"], 4),
                    "orientation": chosen["orientation"],
                    "direct_score": round(
                        chosen["direct_score"], 4
                    ),
                    "reverse_score": round(
                        chosen["reverse_score"], 4
                    ),
                    "exact_time": chosen["exact_time"],
                }

            for candidate in candidates:
                if (
                    candidate["exact_time"]
                    and candidate["score"] >= 0.70
                ):
                    fixture = candidate["fixture"]

                    row["best_exact_time_raw"] = {
                        "api_fixture_id": str(
                            fixture.get("api_fixture_id")
                        ),
                        "api_home": fixture.get("home_name"),
                        "api_away": fixture.get("away_name"),
                        "api_kickoff": fixture.get("kickoff"),
                        "score": round(
                            candidate["score"], 4
                        ),
                        "orientation": candidate["orientation"],
                        "direct_score": round(
                            candidate["direct_score"], 4
                        ),
                        "reverse_score": round(
                            candidate["reverse_score"], 4
                        ),
                    }
                    break

            rows.append(row)

        cases.append(
            {
                "date": date,
                "beton_snapshot": str(beton_path),
                "raw_report": str(raw_path),
                "beton_events": len(events),
                "raw_api_fixtures": len(fixtures),
                "classification_counts": counts,
                "passB_none_events": sum(
                    1 for row in rows if row["passB_none"]
                ),
                "passB_none_with_raw_exact_team_match": sum(
                    1
                    for row in rows
                    if row["passB_none"]
                    and row["classification"]
                    == "TEAM_MATCH_EXACT_TIME"
                ),
                "passB_none_with_raw_time_mismatch": sum(
                    1
                    for row in rows
                    if row["passB_none"]
                    and row["classification"]
                    == "TEAM_MATCH_TIME_MISMATCH"
                ),
                "passB_none_without_raw_team_match": sum(
                    1
                    for row in rows
                    if row["passB_none"]
                    and row["classification"]
                    == "NO_TEAM_MATCH"
                ),
                "rows": rows,
            }
        )

        print("=" * 110)
        print(
            f"DATE {date} — RAW UNIVERSE INTEGRITY"
        )
        print("=" * 110)
        print(
            f"BETON events: {len(events)} | "
            f"RAW API fixtures: {len(fixtures)}"
        )
        print(
            "CLASSIFICATION:",
            json.dumps(
                counts,
                ensure_ascii=False,
                sort_keys=True,
            ),
        )
        print()
        passb_none_rows = [
            row for row in rows if row["passB_none"]
        ]
        print(
            "PASS B NONE EVENTS:",
            len(passb_none_rows)
        )
        print(
            "  raw exact-team:",
            sum(
                row["classification"]
                == "TEAM_MATCH_EXACT_TIME"
                for row in passb_none_rows
            ),
        )
        print(
            "  raw team + time mismatch:",
            sum(
                row["classification"]
                == "TEAM_MATCH_TIME_MISMATCH"
                for row in passb_none_rows
            ),
        )
        print(
            "  no raw team match:",
            sum(
                row["classification"]
                == "NO_TEAM_MATCH"
                for row in passb_none_rows
            ),
        )
        print()
        print("PASS B NONE → RAW UNIVERSE RECOVERY CANDIDATES")
        print("-" * 110)
        for row in passb_none_rows:
            if row["classification"] == "NO_TEAM_MATCH":
                continue
            best = row["best_raw"]
            print(
                f'  {row["beton_event_id"]} | '
                f'{row["beton_home"]} — {row["beton_away"]}'
            )
            if best:
                print(
                    f'    RAW -> {best["api_fixture_id"]} | '
                    f'{best["api_home"]} — {best["api_away"]} | '
                    f'delta={best["delta_seconds"]}s | '
                    f'score={best["score"]} | '
                    f'exact={best["exact_time"]}'
                )
        print()

        for classification in (
            "TEAM_MATCH_EXACT_TIME",
            "TEAM_MATCH_TIME_MISMATCH",
            "NO_TEAM_MATCH",
        ):
            subset = [
                row
                for row in rows
                if row["classification"] == classification
            ]

            print(
                f"{classification}: {len(subset)}"
            )

            # For TEAM_MATCH_EXACT_TIME, show only the first
            # few because the interesting forensic population
            # is the time-mismatch / no-match cohort.
            display_rows = subset[:top]

            for row in display_rows:
                print(
                    f'  {row["beton_event_id"]} | '
                    f'{row["beton_home"]} — '
                    f'{row["beton_away"]}'
                )

                best = row["best_raw"]
                exact = row["best_exact_time_raw"]

                if best:
                    print(
                        f'    BEST RAW  -> '
                        f'{best["api_fixture_id"]} | '
                        f'{best["api_home"]} — '
                        f'{best["api_away"]} | '
                        f'delta={best["delta_seconds"]}s | '
                        f'score={best["score"]} | '
                        f'exact={best["exact_time"]}'
                    )

                if (
                    exact
                    and (
                        not best
                        or exact["api_fixture_id"]
                        != best["api_fixture_id"]
                    )
                ):
                    print(
                        f'    BEST EXACT -> '
                        f'{exact["api_fixture_id"]} | '
                        f'{exact["api_home"]} — '
                        f'{exact["api_away"]} | '
                        f'score={exact["score"]}'
                    )

            print()

    payload = {
        "schema_version": (
            "beton_identity_v1_2_passB1_raw_universe_integrity"
        ),
        "experiment": (
            "BETON versus full RAW API-Football universe"
        ),
        "rules": [
            "all BETON events inspected",
            "RAW API universe is authoritative for this audit",
            "team identity is evaluated independently of exact-time candidate filtering",
            "exact-time is classified, not used as the initial universe restriction",
            "no database writes",
            "no production resolver changes",
            "no mappings promoted",
        ],
        "cases": cases,
        "no_database_writes": True,
        "no_production_code_changes": True,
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
        / "raw_universe_integrity_2026-09-30_2026-10-01.json"
    )

    output_path.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    print("=" * 110)
    print("PASS B.1 COMPLETE")
    print(f"REPORT: {output_path}")
    print("NO DATABASE WRITES")
    print("NO PRODUCTION CODE CHANGES")


if BaseCommand is not None:

    class Command(BaseCommand):
        help = (
            "PASS B.1 forensic audit: compare BETON against "
            "the complete RAW API-Football universe."
        )

        def add_arguments(self, parser):
            parser.add_argument(
                "--top",
                type=int,
                default=10,
            )

        def handle(self, *args, **options):
            run_audit(options["top"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--top",
        type=int,
        default=10,
    )
    args = parser.parse_args()
    run_audit(args.top)


if __name__ == "__main__":
    main()
