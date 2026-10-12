"""Read-only normalization and coverage audit of full-match API-Football odds."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import re
from statistics import median
from zoneinfo import ZoneInfo

from django.core.management.base import CommandError


TIMEZONE = ZoneInfo("Europe/Kyiv")
FAMILIES = ("1X2", "DOUBLE_CHANCE", "DNB", "ASIAN_HANDICAP",
            "TOTAL_GOALS", "BTTS", "TEAM_TOTALS")
PROVIDER_MARKETS = {
    "1": ("1X2", "Match Winner"),
    "12": ("DOUBLE_CHANCE", "Double Chance"),
    "4": ("ASIAN_HANDICAP", "Asian Handicap"),
    "5": ("TOTAL_GOALS", "Goals Over/Under"),
    "8": ("BTTS", "Both Teams Score"),
    "16": ("TEAM_TOTALS", "Total - Home"),
    "17": ("TEAM_TOTALS", "Total - Away"),
}
EXPECTED_SIDES = {"1X2": 3, "DOUBLE_CHANCE": 3, "DNB": 2,
                  "ASIAN_HANDICAP": 2, "TOTAL_GOALS": 2, "BTTS": 2,
                  "TEAM_TOTALS": 2}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
ODDS_BUCKETS = ("<1.20", "1.20-1.39", "1.40-1.59", "1.60-1.79",
                "1.80-1.99", "2.00-2.24", "2.25-2.49", "2.50-2.74",
                "2.75-3.00", ">3.00")
SETTLEMENT = {
    "1X2": ("SIMPLE", "H/D/A from final score"),
    "DOUBLE_CHANCE": ("SIMPLE", "Union of two final H/D/A results"),
    "DNB": ("MEDIUM", "Draw void/push, home or away win/loss; explicit full-match market absent"),
    "ASIAN_HANDICAP": ("COMPLEX", "Quarter lines need split stakes, half win/loss, integer push"),
    "TOTAL_GOALS": ("COMPLEX", "Integer/quarter lines need push and split-stake settlement"),
    "BTTS": ("SIMPLE", "Both final scores positive for YES"),
    "TEAM_TOTALS": ("COMPLEX", "Team score known; integer/quarter lines need push/split stakes"),
}
MODEL = {
    "1X2": "Existing M2b/M3b/M4/M5/M6 and M10R; no new model needed",
    "DOUBLE_CHANCE": "Sum a coherent 1X2 probability triplet; M10R candidate probabilities are not jointly normalized",
    "DNB": "Derive conditional H/A given no draw from a coherent 1X2 triplet; account for void stake",
    "ASIAN_HANDICAP": "M2b/M6 Poisson score distribution can approximate handicap outcomes",
    "TOTAL_GOALS": "M2b/M6 Poisson lambdas can approximate goal-total distribution",
    "BTTS": "M2b/M6 Poisson lambdas can approximate P(both score)",
    "TEAM_TOTALS": "M2b/M6 Poisson lambdas can approximate each team's goal distribution",
}


def aware(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value is None or value.tzinfo is None:
        raise ValueError("Missing or naive timestamp")
    return value


def local_day(kickoff):
    return aware(kickoff).astimezone(TIMEZONE).date().isoformat()


def normalize_market(market_id, name):
    key = str(market_id)
    if key in PROVIDER_MARKETS:
        family, expected_name = PROVIDER_MARKETS[key]
        if name != expected_name:
            return None, "inconsistent_naming"
        return family, None
    # Only an explicit full-match name qualifies as DNB. API bet 109 is first half.
    if name == "Draw No Bet":
        return "DNB", None
    return None, None


def parse_line(value):
    try:
        parsed = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Invalid market line") from None
    if not parsed.is_finite() or parsed < -100 or parsed > 100:
        raise ValueError("Invalid market line")
    return float(parsed) if parsed else 0.0


def normalize_outcome(family, name, market_id=None):
    name = str(name).strip()
    if family == "1X2":
        sides = {"Home": "H", "Draw": "D", "Away": "A"}
        return (None, sides[name]) if name in sides else None
    if family == "DOUBLE_CHANCE":
        sides = {frozenset(("Home", "Draw")): "1X",
                 frozenset(("Home", "Away")): "12",
                 frozenset(("Draw", "Away")): "X2"}
        return (None, sides[frozenset(name.split("/"))]) if frozenset(name.split("/")) in sides else None
    if family == "DNB":
        return (0.0, name.upper()) if name in ("Home", "Away") else None
    if family == "BTTS":
        return (None, name.upper()) if name in ("Yes", "No") else None
    if family == "ASIAN_HANDICAP":
        match = re.fullmatch(r"(Home|Away)\s+([+-]?\d+(?:\.\d+)?)", name)
        return (parse_line(match[2]), match[1].upper()) if match else None
    if family in ("TOTAL_GOALS", "TEAM_TOTALS"):
        match = re.fullmatch(r"(Over|Under)\s+(\d+(?:\.\d+)?)", name)
        if not match:
            return None
        side = match[1].upper()
        if family == "TEAM_TOTALS":
            side = ("HOME_" if str(market_id) == "16" else "AWAY_") + side
        return parse_line(match[2]), side
    return None


def valid_odds(value):
    if value is None or value == "":
        return None, "missing_odds"
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None, "malformed_values"
    if not number.is_finite():
        return None, "malformed_values"
    if number <= 1:
        return None, "impossible_odds"
    return float(number), None


def odds_bucket(odds):
    if odds < 1.2: return "<1.20"
    if odds < 1.4: return "1.20-1.39"
    if odds < 1.6: return "1.40-1.59"
    if odds < 1.8: return "1.60-1.79"
    if odds < 2.0: return "1.80-1.99"
    if odds < 2.25: return "2.00-2.24"
    if odds < 2.5: return "2.25-2.49"
    if odds < 2.75: return "2.50-2.74"
    if odds <= 3.0: return "2.75-3.00"
    return ">3.00"


def snapshot_valid(snapshot, as_of):
    if not snapshot["available"]:
        return "unavailable_snapshot"
    try:
        kickoff = aware(snapshot["kickoff"])
        captured = aware(snapshot["captured_at"])
        updated = aware(snapshot["source_updated_at"])
    except ValueError:
        return "missing_or_naive_timestamp"
    if captured >= kickoff or updated >= kickoff:
        return "post_kickoff_timestamp"
    if captured > as_of or updated > as_of:
        return "after_audit_as_of"
    return None


def response_blocks(raw):
    if not isinstance(raw, dict):
        raise ValueError("Malformed raw payload")
    pages = raw.get("pages", [raw])
    if not isinstance(pages, list):
        raise ValueError("Malformed raw pages")
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("response"), list):
            raise ValueError("Malformed raw response")
        for response in page["response"]:
            yield response


def normalize_snapshot(snapshot, quality):
    """One quote per book/outcome; one representative opportunity across books."""
    by_key = defaultdict(lambda: defaultdict(list))
    family_sides = defaultdict(set)
    try:
        responses = list(response_blocks(snapshot["raw_data"]))
    except ValueError:
        quality["MALFORMED_PAYLOAD"]["malformed_values"] += 1
        return []
    for response in responses:
        if not isinstance(response, dict) or not isinstance(response.get("bookmakers"), list):
            quality["MALFORMED_PAYLOAD"]["malformed_values"] += 1
            continue
        for book in response["bookmakers"]:
            if not isinstance(book, dict) or not isinstance(book.get("bets"), list):
                quality["MALFORMED_PAYLOAD"]["malformed_values"] += 1
                continue
            identity = str(book.get("id") or book.get("name") or "")
            if not identity:
                quality["MALFORMED_PAYLOAD"]["missing_bookmaker"] += 1
                continue
            for bet in book["bets"]:
                if not isinstance(bet, dict):
                    quality["MALFORMED_PAYLOAD"]["malformed_values"] += 1
                    continue
                family, issue = normalize_market(bet.get("id"), bet.get("name"))
                if issue:
                    quality[PROVIDER_MARKETS[str(bet.get("id"))][0]][issue] += 1
                    continue
                if family is None:
                    continue
                if not isinstance(bet.get("values"), list):
                    quality[family]["malformed_values"] += 1
                    continue
                for item in bet["values"]:
                    if not isinstance(item, dict):
                        quality[family]["malformed_values"] += 1
                        continue
                    try:
                        parsed = normalize_outcome(family, item.get("value"), bet.get("id"))
                    except ValueError:
                        parsed = None
                    if parsed is None:
                        quality[family]["line_or_outcome_parse_failures"] += 1
                        continue
                    odds, issue = valid_odds(item.get("odd"))
                    if issue:
                        quality[family][issue] += 1
                        continue
                    line, outcome = parsed
                    key = (family, line, outcome)
                    if by_key[key][identity]:
                        quality[family]["duplicate_outcomes"] += 1
                    by_key[key][identity].append(odds)
                    # For handicap, opposite side lines form one pair.
                    pair_line = abs(line) if family == "ASIAN_HANDICAP" else line
                    pair_side = outcome.split("_")[-1] if family == "TEAM_TOTALS" else outcome
                    if family == "TEAM_TOTALS":
                        pair_line = (outcome.split("_")[0], line)
                    family_sides[(family, pair_line)].add(pair_side)
    one_sided_families = set()
    for (family, _), sides in family_sides.items():
        if len(sides) < EXPECTED_SIDES[family]:
            quality[family]["one_sided_match_lines"] += 1
            one_sided_families.add(family)
    for family in one_sided_families:
        quality[family]["matches_with_one_sided_market_line"] += 1
    result = []
    for (family, line, outcome), books in sorted(by_key.items(), key=lambda x: str(x[0])):
        per_book = [median(values) for _, values in sorted(books.items())]
        result.append(dict(match_id=int(snapshot["match_id"]), kickoff=aware(snapshot["kickoff"]).isoformat(),
                           local_date=local_day(snapshot["kickoff"]),
                           market_family=family, line=line, outcome=outcome,
                           median_odds=median(per_book), best_odds=max(per_book),
                           bookmaker_count=len(per_book), phase="future" if aware(snapshot["kickoff"]) >
                           snapshot["as_of"] else "historical", pre_match_valid=True))
    return result


def quantiles(values):
    if not values:
        return {key: None for key in ("min", "p10", "p25", "p50", "p75", "p90", "max")}
    ordered = sorted(values)
    def pct(p):
        rank = (len(ordered)-1)*p
        low = math.floor(rank)
        high = math.ceil(rank)
        return ordered[low] + (ordered[high]-ordered[low])*(rank-low)
    return dict(min=ordered[0], p10=pct(.1), p25=pct(.25), p50=pct(.5),
                p75=pct(.75), p90=pct(.9), max=ordered[-1])


def date_range(start, end):
    if start is None or end is None:
        return []
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    return [(first + timedelta(days=i)).isoformat() for i in range((last-first).days+1)]


def phase_report(rows, valid_snapshots, phase):
    subset = [row for row in rows if row["phase"] == phase]
    snapshots = [row for row in valid_snapshots if row["phase"] == phase]
    match_dates = {int(row["match_id"]): local_day(row["kickoff"]) for row in snapshots}
    all_days = date_range(min(match_dates.values(), default=None), max(match_dates.values(), default=None))
    by_family = {family: [row for row in subset if row["market_family"] == family] for family in FAMILIES}
    primary = {family: [row for row in by_family[family] if 1.4 <= row["median_odds"] < 2.5]
               for family in FAMILIES}
    coverage, daily, weekday, incremental, odds_distribution, lines = {}, {}, {}, {}, {}, {}
    for family in FAMILIES:
        family_rows = by_family[family]
        primary_rows = primary[family]
        primary_matches = {row["match_id"] for row in primary_rows}
        counts = Counter(row["match_id"] for row in primary_rows)
        books = [row["bookmaker_count"] for row in family_rows]
        coverage[family] = dict(matches_with_market=len({row["match_id"] for row in family_rows}),
                                coverage_pct=100*len({row["match_id"] for row in family_rows})/len(match_dates)
                                if match_dates else None,
                                normalized_outcome_opportunities=len(family_rows),
                                primary_opportunities=len(primary_rows),
                                shadow_opportunities=sum(1 for row in family_rows if 1.4 <= row["median_odds"] <= 3),
                                primary_best_odds_opportunities=sum(1 for row in family_rows if 1.4 <= row["best_odds"] < 2.5),
                                primary_eligible_matches=len(primary_matches),
                                median_primary_opportunities_per_eligible_match=median(counts.values()) if counts else None,
                                bookmaker_count=quantiles(books))
        per_day = Counter(row["local_date"] for row in primary_rows)
        daily[family] = dict(**quantiles([per_day[day] for day in all_days]),
                             calendar_days=len(all_days), total=sum(per_day.values()),
                             by_date={day: per_day[day] for day in all_days})
        weekday[family] = {}
        for name in WEEKDAYS:
            dates = [day for day in all_days if date.fromisoformat(day).strftime("%A") == name]
            day_matches = [len({row["match_id"] for row in primary_rows if row["local_date"] == day}) for day in dates]
            day_opps = [per_day[day] for day in dates]
            weekday[family][name] = dict(observed_days=len(dates),
                                        avg_matches_per_day=sum(day_matches)/len(dates) if dates else None,
                                        median_opportunities_per_day=median(day_opps) if dates else None,
                                        primary_opportunities_total=sum(day_opps))
        odds_distribution[family] = {bucket: sum(odds_bucket(row["median_odds"]) == bucket
                                                   for row in family_rows) for bucket in ODDS_BUCKETS}
        if family in ("ASIAN_HANDICAP", "TOTAL_GOALS", "TEAM_TOTALS"):
            line_groups = defaultdict(list)
            for row in family_rows:
                line_groups[row["line"]].append(row)
            lines[family] = [{"line": line, "matches": len({row["match_id"] for row in group}),
                              "sides": dict(Counter(row["outcome"] for row in group)),
                              "primary_opportunities": sum(1 for row in group if 1.4 <= row["median_odds"] < 2.5)}
                             for line, group in sorted(line_groups.items())]
    baseline = primary["1X2"]
    baseline_matches = {row["match_id"] for row in baseline}
    baseline_daily = Counter(row["local_date"] for row in baseline)
    baseline_median = median([baseline_daily[day] for day in all_days]) if all_days else None
    for family in FAMILIES[1:]:
        family_rows = primary[family]
        family_matches = {row["match_id"] for row in family_rows}
        family_daily = Counter(row["local_date"] for row in family_rows)
        combined = [baseline_daily[day] + family_daily[day] for day in all_days]
        weak_days = [day for day in all_days if date.fromisoformat(day).weekday() < 4]
        incremental[family] = dict(delta_primary_opportunities=len(family_rows),
                                   delta_median_opportunities_per_day=median(combined)-baseline_median if all_days else None,
                                   delta_monday_thursday_opportunities=sum(family_daily[day] for day in weak_days),
                                   unique_matches_without_primary_1x2=len(family_matches-baseline_matches),
                                   combined_unique_matches=len(family_matches | baseline_matches),
                                   combined_market_opportunities=len(baseline)+len(family_rows))
    return dict(valid_matches_with_any_market_data=len(match_dates),
                earliest_kickoff=min((row["kickoff"] for row in snapshots), default=None),
                latest_kickoff=max((row["kickoff"] for row in snapshots), default=None),
                coverage=coverage, daily_primary_availability=daily,
                weekday_primary_availability=weekday, incremental_vs_1x2=incremental,
                odds_distribution=odds_distribution, line_coverage=lines,
                daily_inventory=[{"local_date": day, "weekday": date.fromisoformat(day).strftime("%A"),
                                  "unique_matches_with_any_market":len({mid for mid, d in match_dates.items() if d == day}),
                                  **{family: daily[family]["by_date"][day] for family in FAMILIES}}
                                 for day in all_days])


def audit_snapshots(snapshots, as_of):
    """Stream DB snapshots in deterministic order; return report, inventory, input hash."""
    as_of = aware(as_of)
    digest = hashlib.sha256()
    quality = defaultdict(Counter)
    selected_matches = set()
    stats = Counter()
    valid_rows = 0
    valid = []
    inventory = []
    for snapshot in snapshots:
        stats["snapshot_rows"] += 1
        raw = dict(snapshot)
        payload = json.dumps({k: (v.isoformat() if isinstance(v, datetime) else v)
                              for k, v in raw.items() if k != "as_of"}, sort_keys=True, separators=(",", ":"), default=str)
        digest.update(payload.encode())
        digest.update(b"\n")
        reason = snapshot_valid(raw, as_of)
        if reason:
            stats[reason] += 1
            continue
        valid_rows += 1
        match_id = int(raw["match_id"])
        if match_id in selected_matches:
            continue
        selected_matches.add(match_id)
        raw["as_of"] = as_of
        phase = "future" if aware(raw["kickoff"]) > as_of else "historical"
        valid.append({"match_id": match_id, "kickoff": aware(raw["kickoff"]).isoformat(), "phase": phase})
        inventory.extend(normalize_snapshot(raw, quality))
    stats["valid_latest_snapshots"] = len(selected_matches)
    stats["deduplicated_valid_snapshots"] = valid_rows-len(selected_matches)
    keys = [(row["match_id"], row["market_family"], row["line"], row["outcome"]) for row in inventory]
    if len(keys) != len(set(keys)):
        raise CommandError("Duplicate normalized market opportunity")
    inventory.sort(key=lambda row: (row["kickoff"], row["match_id"], row["market_family"],
                                    -999 if row["line"] is None else row["line"], row["outcome"]))
    report = dict(experiment="market_universe_audit_v1", generated_at=as_of.isoformat(),
                  timezone="Europe/Kyiv", snapshot_policy="latest valid pre-match T24 snapshot per match; one exists in current DB",
                  representative_odds="median across bookmakers; best separately; within-book aliases deduped by median",
                  odds_bands={"PRIMARY": "1.40 <= median odds < 2.50", "SHADOW": "1.40 <= median odds <= 3.00"},
                  source_stats=dict(stats), data_quality={family: dict(quality[family]) for family in (*FAMILIES,"MALFORMED_PAYLOAD")},
                  historical=phase_report(inventory, valid, "historical"),
                  future=phase_report(inventory, valid, "future"),
                  settlement_feasibility={f: {"complexity": SETTLEMENT[f][0], "notes": SETTLEMENT[f][1]} for f in FAMILIES},
                  model_feasibility=MODEL,
                  no_model_training=True, no_selection_optimization=True, no_product_changes=True)
    return report, inventory, digest.hexdigest()


def scorecard(report):
    historical, future = report["historical"], report["future"]
    result = {}
    for family in FAMILIES:
        h, f = historical["coverage"][family], future["coverage"][family]
        delta = historical["incremental_vs_1x2"].get(family, {})
        books = h["bookmaker_count"]["p50"]
        def grade(value, high, medium):
            return "HIGH" if value >= high else "MEDIUM" if value >= medium else "LOW"
        result[family] = dict(
            historical_coverage=grade(h["coverage_pct"] or 0, 60, 20),
            current_future_coverage=grade(f["coverage_pct"] or 0, 60, 20),
            weekday_availability_gain=grade(delta.get("delta_monday_thursday_opportunities", 0), 100, 20),
            settlement_simplicity={"SIMPLE": "HIGH", "MEDIUM": "MEDIUM", "COMPLEX": "LOW"}[SETTLEMENT[family][0]],
            probability_derivability="HIGH" if family in ("1X2", "DOUBLE_CHANCE") else "MEDIUM",
            bookmaker_data_quality=grade(books or 0, 5, 2),
        )
    return result


def recommend(report):
    """Technical next experiment, no threshold or product policy selection."""
    h = report["historical"]
    dc = h["incremental_vs_1x2"]["DOUBLE_CHANCE"]
    btts = h["incremental_vs_1x2"]["BTTS"]
    if (btts["unique_matches_without_primary_1x2"] > dc["unique_matches_without_primary_1x2"]
            and btts["delta_monday_thursday_opportunities"] > dc["delta_monday_thursday_opportunities"]
            and h["coverage"]["BTTS"]["bookmaker_count"]["p50"] >= 2):
        return {"family": "BTTS", "reason": "more new PRIMARY matches and Monday–Thursday opportunities than Double Chance; simple settlement and observed bookmaker depth",
                "scope": "offline probability feasibility from existing goal-distribution components; separate fresh validation required"}
    if h["coverage"]["DOUBLE_CHANCE"]["primary_opportunities"]:
        return {"family": "DOUBLE_CHANCE", "reason": "observed pre-match coverage; simple settlement; probabilities derivable from 1X2",
                "scope": "offline Candidate Outcome v3 feasibility; separate fresh validation required"}
    return {"family": None, "reason": "No audited family has enough observed pre-match availability",
            "scope": "collect more data before scorer work"}


def format_number(value, digits=1):
    return "n/a" if value is None else f"{value:.{digits}f}"


def render_report(report):
    """Full deterministic human report; CLI can print only its compact sections."""
    h, f = report["historical"], report["future"]
    lines = ["MAGICSCORE MARKET UNIVERSE AUDIT v1", "",
             "RAW MARKET AVAILABILITY ONLY — no picks, probabilities, or selection strategy",
             "Multiple handicap/total lines on one match are correlated opportunities, not independent matches.", "",
             "DATA SOURCE",
             "ApiFootballOddsSnapshot.raw_data: complete API-Football response with bookmakers/bets/values; T24, one DB row per match.",
             "ProspectiveBet / OddsPapi: DB row count %s; local historical cache files %s; excluded from match coverage due to separate fixture mapping/timestamp policy." %
             (report["source_discovery"]["oddspapi_prospective_bet_rows"], report["source_discovery"]["oddspapi_historical_cache_files"]),
             "Historical market CSV/cohort sources: excluded from this strict captured_at < kickoff audit because per-row capture time is unavailable.",
             "Full-match DNB requires exact provider name 'Draw No Bet'; 'Home/Away' is ambiguous and is excluded.",
             f"DB source sha256: {report['source_sha256']}",
             f"Snapshots: {report['source_stats']['snapshot_rows']} total, {report['source_stats']['valid_latest_snapshots']} valid latest pre-match",
             "", "DATE RANGE",
             f"Historical: {h['earliest_kickoff']} .. {h['latest_kickoff']} ({h['valid_matches_with_any_market_data']} matches)",
             f"Future at {report['generated_at']}: {f['earliest_kickoff']} .. {f['latest_kickoff']} ({f['valid_matches_with_any_market_data']} matches)",
             "", "MARKET COVERAGE — HISTORICAL; median bookmaker odds determine PRIMARY/SHADOW",
             "FAMILY            MATCHES COVER% ALL_OPPS PRIMARY SHADOW MED_OPP/MATCH MED_BOOKS"]
    for family in FAMILIES:
        item = h["coverage"][family]
        lines.append(f"{family:<18} {item['matches_with_market']:7} {format_number(item['coverage_pct']):>6} "
                     f"{item['normalized_outcome_opportunities']:8} {item['primary_opportunities']:7} "
                     f"{item['shadow_opportunities']:6} "
                     f"{format_number(item['median_primary_opportunities_per_eligible_match']):>13} "
                     f"{format_number(item['bookmaker_count']['p50']):>9}")
    lines += ["", "CURRENT FUTURE INVENTORY — same strict pre-match policy",
              "FAMILY            MATCHES PRIMARY SHADOW MED_BOOKS"]
    for family in FAMILIES:
        item = f["coverage"][family]
        lines.append(f"{family:<18} {item['matches_with_market']:7} {item['primary_opportunities']:7} "
                     f"{item['shadow_opportunities']:6} {format_number(item['bookmaker_count']['p50']):>9}")
    lines += ["", "DAILY PRIMARY AVAILABILITY — HISTORICAL, Europe/Kyiv, zero days included",
              "FAMILY             DAYS MED/DAY P10 P25 P50 P75 P90 MIN MAX"]
    for family in FAMILIES:
        item = h["daily_primary_availability"][family]
        lines.append(f"{family:<18} {item['calendar_days']:4} " + " ".join(
            format_number(item[key]) for key in ("p50", "p10", "p25", "p50", "p75", "p90", "min", "max")))
    lines += ["", "MON-THU AVAILABILITY — HISTORICAL",
              "FAMILY             OPPS MON-THU DELTA MED/DAY  MATCHES W/O PRIMARY 1X2"]
    for family in FAMILIES[1:]:
        item = h["incremental_vs_1x2"][family]
        lines.append(f"{family:<18} {item['delta_monday_thursday_opportunities']:11} "
                     f"{format_number(item['delta_median_opportunities_per_day']):>13} "
                     f"{item['unique_matches_without_primary_1x2']:22}")
    lines += ["", "INCREMENTAL COVERAGE VS 1X2 — HISTORICAL",
              "FAMILY             DELTA PRIMARY  DELTA MON-THU  NEW UNIQUE MATCHES  COMBINED UNIQUE MATCHES"]
    for family in FAMILIES[1:]:
        item = h["incremental_vs_1x2"][family]
        lines.append(f"{family:<18} {item['delta_primary_opportunities']:13} "
                     f"{item['delta_monday_thursday_opportunities']:14} "
                     f"{item['unique_matches_without_primary_1x2']:19} "
                     f"{item['combined_unique_matches']:23}")
    lines += ["", "MON-THU COMBINATIONS VS 1X2 ONLY — historical PRIMARY, distinct matches separately from market opportunities",
              "COMBINATION        UNIQUE MATCHES  TOTAL OPPORTUNITIES  MON-THU OPPORTUNITIES"]
    baseline = h["coverage"]["1X2"]
    baseline_weak = sum(h["weekday_primary_availability"]["1X2"][day]["primary_opportunities_total"]
                        for day in WEEKDAYS[:4])
    lines.append(f"1X2 ONLY           {baseline['primary_eligible_matches']:14} "
                 f"{baseline['primary_opportunities']:20} {baseline_weak:22}")
    for family in FAMILIES[1:]:
        item = h["incremental_vs_1x2"][family]
        lines.append(f"1X2 + {family:<12} {item['combined_unique_matches']:14} "
                     f"{item['combined_market_opportunities']:20} "
                     f"{baseline_weak + item['delta_monday_thursday_opportunities']:22}")
    lines += ["", "WEEKDAY PRIMARY AVAILABILITY — HISTORICAL; observed days / avg eligible matches / median opps / total opps"]
    for family in FAMILIES:
        lines.append(f"{family}:")
        for day in WEEKDAYS:
            item = h["weekday_primary_availability"][family][day]
            lines.append(f"  {day:<10} {item['observed_days']:3} "
                         f"{format_number(item['avg_matches_per_day']):>6} "
                         f"{format_number(item['median_opportunities_per_day']):>6} "
                         f"{item['primary_opportunities_total']:6}")
    lines += ["", "RAW DAILY PRIMARY INVENTORY — HISTORICAL",
              "DATE        MATCHES  1X2  DC  DNB  AH  TOTAL  BTTS  TEAM_TOTALS"]
    for item in h["daily_inventory"]:
        lines.append(f"{item['local_date']} {item['unique_matches_with_any_market']:7} "
                     + " ".join(f"{item[family]:5}" for family in FAMILIES))
    lines += ["", "RAW DAILY PRIMARY INVENTORY — CURRENT FUTURE AS-OF",
              "DATE        MATCHES  1X2  DC  DNB  AH  TOTAL  BTTS  TEAM_TOTALS"]
    for item in f["daily_inventory"]:
        lines.append(f"{item['local_date']} {item['unique_matches_with_any_market']:7} "
                     + " ".join(f"{item[family]:5}" for family in FAMILIES))
    lines += ["", "LINE COVERAGE — all observed signed lines; PRIMARY by median odds"]
    for family in ("ASIAN_HANDICAP", "TOTAL_GOALS", "TEAM_TOTALS"):
        lines.append(f"{family}: LINE / MATCHES / SIDES / PRIMARY_OPPS")
        for item in h["line_coverage"][family]:
            lines.append(f"  {item['line']:>6g}  {item['matches']:6}  {json.dumps(item['sides'],sort_keys=True)}  "
                         f"{item['primary_opportunities']:6}")
    lines += ["", "ODDS DISTRIBUTION — historical normalized opportunities, median across books"]
    for family in FAMILIES:
        lines.append(f"{family}: " + " ".join(f"{bucket}={h['odds_distribution'][family][bucket]}" for bucket in ODDS_BUCKETS))
    lines += ["", "BOOKMAKER COVERAGE — historical p25/p50/p75/max per normalized opportunity"]
    for family in FAMILIES:
        b = h["coverage"][family]["bookmaker_count"]
        lines.append(f"{family:<18} " + " / ".join(format_number(b[key]) for key in ("p25","p50","p75","max")))
    lines += ["", "DATA QUALITY — invalid/excluded snapshot rows"]
    for key, count in sorted(report["source_stats"].items()):
        lines.append(f"{key}: {count}")
    lines.append("DATA QUALITY — market outcomes; counters are occurrences, not unique matches")
    for family in (*FAMILIES, "MALFORMED_PAYLOAD"):
        lines.append(f"{family}: {json.dumps(report['data_quality'][family],sort_keys=True)}")
    lines += ["", "SETTLEMENT FEASIBILITY — no settlement engine implemented"]
    for family in FAMILIES:
        item = report["settlement_feasibility"][family]
        lines.append(f"{family:<18} {item['complexity']:<7} {item['notes']}")
    lines += ["", "MODEL FEASIBILITY — no models trained"]
    for family in FAMILIES:
        lines.append(f"{family:<18} {report['model_feasibility'][family]}")
    lines += ["", "TECHNICAL SCORECARD — HIGH/MEDIUM/LOW are descriptive fixed rubrics"]
    for family in FAMILIES:
        lines.append(f"{family}: {json.dumps(report['scorecard'][family],sort_keys=True)}")
    recommendation = report["recommended_next_experiment"]
    lines += ["", "RECOMMENDED NEXT EXPERIMENT",
              f"{recommendation['family']}: {recommendation['reason']}",
              recommendation["scope"],
              "No market is a product winner; fresh prospective evaluation is required."]
    return "\n".join(lines) + "\n"
