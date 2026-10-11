"""Compact read-only dashboard for active Magicscore prospective experiments."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import datetime, timezone
from io import StringIO
import json
import re
from pathlib import Path

from django.conf import settings
from django.core.management import call_command, get_commands
from django.core.management.base import BaseCommand


CHECKPOINTS = (50, 100, 250, 500, 1000, 2000)


@dataclass(frozen=True)
class StreamSpec:
    key: str
    title: str
    command: str
    parser: str
    focus_policy: str
    raw_patterns: tuple[str, ...] = ()
    days_patterns: tuple[str, ...] = ()


STREAMS = (
    StreamSpec(
        "M7R",
        "M7R rich 1X2",
        "report_magicscore_m7r_shadow",
        "m7r",
        "M7R_EV05",
        raw_patterns=(
            r"Settled candidate rows:\s*(\d+)",
        ),
    ),
    StreamSpec(
        "M10R",
        "M10R residual 1X2",
        "report_magicscore_m10r_shadow",
        "m10r",
        "M10R_EV05",
        raw_patterns=(
            r"Rich candidates:\s*\d+\s+settled:\s*(\d+)",
        ),
    ),
    StreamSpec(
        "M12",
        "M12 daily 1X2",
        "report_magicscore_m12_shadow",
        "m12",
        "M12_TOP5",
        days_patterns=(
            r"DAYS:\s*finalized=(\d+)",
        ),
    ),
    StreamSpec(
        "M13U",
        "M13U BTTS",
        "report_magicscore_btts_m13_shadow",
        "m13",
        "M13U_TOP5",
        raw_patterns=(
            r"Candidates\s+\d+;\s+settled\s+(\d+)",
        ),
        days_patterns=(
            r"finalized days\s+(\d+)",
        ),
    ),
    StreamSpec(
        "M14",
        "M14 O/U 2.5",
        "report_magicscore_m14_25_shadow",
        "m14",
        "M14_TOP10",
        raw_patterns=(
            r"[Ss]ettled(?: rows)?[^0-9]*(\d+)",
        ),
        days_patterns=(
            r"[Ff]inalized days[^0-9]*(\d+)",
        ),
    ),
    StreamSpec(
        "DC_MKT",
        "Double Chance market control",
        "report_magicscore_m15_shadow",
        "m15",
        "MARKET_TOP5",
        raw_patterns=(
            r"Settled\s*/\s*pending:\s*(\d+)\s*/",
        ),
        days_patterns=(
            r"Finalized days:\s*(\d+)",
        ),
    ),
    StreamSpec(
        "M15",
        "M15 Double Chance",
        "report_magicscore_m15_shadow",
        "m15",
        "M15_TOP5",
        raw_patterns=(
            r"Settled\s*/\s*pending:\s*(\d+)\s*/",
        ),
        days_patterns=(
            r"Finalized days:\s*(\d+)",
        ),
    ),
    StreamSpec(
        "XM_V1",
        "Cross-Market v1",
        "report_magicscore_cross_market_portfolio",
        "xm1",
        "XM_TOP5",
        days_patterns=(
            r"PROSPECTIVE FINALIZED days=(\d+)",
        ),
    ),
    StreamSpec(
        "XM_A",
        "Portfolio v2 baseline",
        "report_magicscore_cross_market_portfolio_v2",
        "xm2",
        "A_BASE TOP5",
        days_patterns=(
            r"FINALIZED days=(\d+)",
        ),
    ),
    StreamSpec(
        "XM_B",
        "Portfolio v2 + DC MARKET",
        "report_magicscore_cross_market_portfolio_v2",
        "xm2",
        "B_DC_MARKET TOP5",
        days_patterns=(
            r"FINALIZED days=(\d+)",
        ),
    ),
    StreamSpec(
        "XM_C",
        "Portfolio v2 + DC M15",
        "report_magicscore_cross_market_portfolio_v2",
        "xm2",
        "C_DC_M15 TOP5",
        days_patterns=(
            r"FINALIZED days=(\d+)",
        ),
    ),
)


def capture(command):
    """Capture both Django stdout and direct print() calls."""
    buffer = StringIO()

    with redirect_stdout(buffer), redirect_stderr(buffer):
        call_command(
            command,
            stdout=buffer,
            stderr=buffer,
            verbosity=0,
        )

    return buffer.getvalue()


def token_float(value):
    value = str(value).strip()

    if value.lower() in {
        "n/a",
        "none",
        "-",
    }:
        return None

    if value.endswith("%"):
        return float(
            value[:-1]
        ) / 100.0

    return float(value)


def first_int(text, patterns):
    for pattern in patterns:
        match = re.search(
            pattern,
            text,
            re.MULTILINE,
        )

        if match:
            return int(
                match.group(1)
            )

    return None


def policy(
    name,
    picks,
    settled,
    pending,
    accuracy=None,
    odds=None,
    roi=None,
):
    return {
        "policy": name,
        "picks": int(picks),
        "settled": int(settled),
        "pending": int(pending),
        "accuracy": (
            token_float(accuracy)
            if accuracy is not None
            else None
        ),
        "odds": (
            token_float(odds)
            if odds is not None
            else None
        ),
        "roi": (
            token_float(roi)
            if roi is not None
            else None
        ),
    }


def parse_m7r(text):
    result = {}

    pattern = re.compile(
        r"^(M7R_EV(?:05|10))\s+"
        r"(\d+)\s+(\d+)\s+(\d+)\s+"
        r"(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$"
    )

    for line in text.splitlines():
        match = pattern.match(
            line.strip()
        )

        if not match:
            continue

        name = match.group(1)

        result.setdefault(
            name,
            policy(
                name,
                match.group(2),
                match.group(3),
                match.group(4),
                match.group(5),
                match.group(6),
                match.group(8),
            ),
        )

    return result


def parse_m10r(text):
    result = {}

    pattern = re.compile(
        r"^(M10R_EV(?:00|02|05|10))\s+"
        r"(\d+)\s+(\d+)\s+(\d+)\s+"
        r"(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$"
    )

    for line in text.splitlines():
        match = pattern.match(
            line.strip()
        )

        if not match:
            continue

        name = match.group(1)

        result.setdefault(
            name,
            policy(
                name,
                match.group(2),
                match.group(3),
                match.group(4),
                match.group(5),
                match.group(6),
                match.group(8),
            ),
        )

    return result


def parse_m12(text):
    result = {}

    wanted = re.compile(
        r"^M12_(?:TOP(?:1|3|5|10|20)|P(?:60|65|70))$"
    )

    for line in text.splitlines():
        parts = line.split()

        if (
            len(parts) != 10
            or not wanted.match(
                parts[0]
            )
        ):
            continue

        name = parts[0]

        try:
            item = policy(
                name,
                parts[1],
                parts[2],
                parts[3],
                parts[4],
                parts[7],
                parts[9],
            )
        except ValueError:
            continue

        result.setdefault(
            name,
            item,
        )

    return result


def parse_m13(text):
    result = {}

    wanted = re.compile(
        r"^M13U_(?:TOP(?:1|3|5|10|20)|P(?:60|65|70))$"
    )

    for line in text.splitlines():
        parts = line.split()

        if (
            len(parts) < 10
            or not wanted.match(
                parts[0]
            )
        ):
            continue

        name = parts[0]

        try:
            item = policy(
                name,
                parts[1],
                parts[2],
                parts[3],
                parts[4],
                parts[7],
                parts[9],
            )
        except ValueError:
            continue

        result.setdefault(
            name,
            item,
        )

    return result


def parse_m14(text):
    result = {}

    wanted = re.compile(
        r"^(?:"
        r"M14_(?:TOP10|TOP20|P65)"
        r"|M2B_TOP(?:10|20)"
        r"|MARKET_TOP(?:10|20)"
        r")$"
    )

    for line in text.splitlines():
        parts = line.split()

        if (
            len(parts) < 11
            or not wanted.match(
                parts[0]
            )
        ):
            continue

        try:
            item = policy(
                parts[0],
                parts[1],
                parts[2],
                parts[3],
                parts[4],
                parts[9],
                parts[10],
            )
        except ValueError:
            continue

        result.setdefault(
            parts[0],
            item,
        )

    return result


def parse_m15(text):
    result = {}

    wanted = re.compile(
        r"^(?:"
        r"M15_TOP(?:1|3|5|10|20)"
        r"|MARKET_TOP(?:1|3|5|10|20)"
        r")$"
    )

    for line in text.splitlines():
        parts = line.split()

        if (
            len(parts) != 8
            or not wanted.match(
                parts[0]
            )
        ):
            continue

        try:
            item = policy(
                parts[0],
                parts[1],
                parts[2],
                parts[3],
                parts[4],
                parts[6],
                parts[7],
            )
        except ValueError:
            continue

        result.setdefault(
            parts[0],
            item,
        )

    return result


def parse_xm1(text):
    result = {}

    wanted = re.compile(
        r"^XM_(?:TOP(?:1|3|5|10|20)|P(?:60|65|70))$"
    )

    for line in text.splitlines():
        parts = line.split()

        # Finalized policy summary:
        # policy picks settled pending acc mean_p cal ll brier
        # odds profit roi 1x2 btts
        if (
            len(parts) != 14
            or not wanted.match(
                parts[0]
            )
        ):
            continue

        try:
            item = policy(
                parts[0],
                parts[1],
                parts[2],
                parts[3],
                parts[4],
                parts[9],
                parts[11],
            )
        except ValueError:
            continue

        result.setdefault(
            parts[0],
            item,
        )

    return result


def parse_xm2(text):
    result = {}

    arms = {
        "A_BASE",
        "B_DC_MARKET",
        "C_DC_M15",
    }

    wanted_policy = re.compile(
        r"^(?:TOP(?:1|3|5|10|20)|P(?:60|65|70))$"
    )

    for line in text.splitlines():
        parts = line.split()

        # arm policy picks settled pending acc mean_p cal ll brier
        # odds roi 1x2 btts dc full
        if (
            len(parts) != 16
            or parts[0] not in arms
            or not wanted_policy.match(
                parts[1]
            )
        ):
            continue

        name = (
            f"{parts[0]} {parts[1]}"
        )

        try:
            item = policy(
                name,
                parts[2],
                parts[3],
                parts[4],
                parts[5],
                parts[10],
                parts[11],
            )
        except ValueError:
            continue

        result.setdefault(
            name,
            item,
        )

    return result


PARSERS = {
    "m7r": parse_m7r,
    "m10r": parse_m10r,
    "m12": parse_m12,
    "m13": parse_m13,
    "m14": parse_m14,
    "m15": parse_m15,
    "xm1": parse_xm1,
    "xm2": parse_xm2,
}


def next_checkpoint(n):
    for point in CHECKPOINTS:
        if n < point:
            return point

    return None


def sample_status(n):
    if n is None:
        return "NO POLICY DATA"

    if n < 50:
        return "TOO EARLY"

    if n < 100:
        return "FIRST CHECKPOINT"

    if n < 250:
        return "EARLY"

    if n < 500:
        return "DEVELOPING"

    if n < 1000:
        return "MEANINGFUL"

    return "STRONG SAMPLE"


def fmt_int(value):
    return (
        "-"
        if value is None
        else str(value)
    )


def fmt_pct(value):
    return (
        "n/a"
        if value is None
        else f"{value * 100:.1f}%"
    )


def fmt_odds(value):
    return (
        "n/a"
        if value is None
        else f"{value:.3f}"
    )


def compact_policy_line(item):
    n = item[
        "settled"
    ]

    point = next_checkpoint(
        n
    )

    checkpoint = (
        "complete"
        if point is None
        else f"{n}/{point}"
    )

    return (
        f"{item['policy']:<24} "
        f"N={n:<4} "
        f"ACC={fmt_pct(item['accuracy']):>7} "
        f"ODDS={fmt_odds(item['odds']):>5} "
        f"ROI={fmt_pct(item['roi']):>8} "
        f"NEXT={checkpoint}"
    )



def _read_jsonl(path):
    if not path.exists():
        return []

    rows = []

    with path.open(
        "r",
        encoding="utf-8",
    ) as stream:
        for number, line in enumerate(
            stream,
            1,
        ):
            line = line.strip()

            if not line:
                continue

            try:
                rows.append(
                    json.loads(line)
                )
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Invalid JSONL in {path} line {number}"
                ) from exc

    return rows


def candidate_v2_product():
    """Read the existing prospective ledgers. Never settle or mutate them."""
    root = (
        Path(settings.BASE_DIR)
        / "artifacts"
        / "model_arena"
        / "candidate_outcome_v2"
    )

    candidate_path = (
        root / "candidates.jsonl"
    )

    settlement_path = (
        root / "settlements.jsonl"
    )

    candidates = {}

    for row in _read_jsonl(
        candidate_path
    ):
        if (
            row.get("experiment")
            != "candidate_outcome_v2"
        ):
            continue

        if (
            row.get("odds_band")
            != "PRIMARY_140_250"
        ):
            continue

        key = (
            int(row["match_id"]),
            int(row["outcome"]),
        )

        candidates[key] = row

    settlements = {}

    for row in _read_jsonl(
        settlement_path
    ):
        if (
            row.get("experiment")
            != "candidate_outcome_v2"
        ):
            continue

        if (
            row.get("odds_band")
            != "PRIMARY_140_250"
        ):
            continue

        key = (
            int(row["match_id"]),
            int(row["outcome"]),
        )

        # Only settlements for candidates actually present
        # in the current prospective ledger belong here.
        if key not in candidates:
            continue

        settlements[key] = row

    settled_rows = list(
        settlements.values()
    )

    total = len(candidates)
    settled = len(settled_rows)
    pending = total - settled

    if settled:
        accuracy = (
            sum(
                bool(row["hit"])
                for row in settled_rows
            )
            / settled
        )

        average_odds = (
            sum(
                float(row["odds"])
                for row in settled_rows
            )
            / settled
        )

        profit = sum(
            float(row["profit_units"])
            for row in settled_rows
        )

        roi = (
            profit / settled
        )

    else:
        accuracy = None
        average_odds = None
        profit = 0.0
        roi = None

    return {
        "key": "CAND_V2",
        "focus": "PRIMARY_140_250",
        "total": total,
        "settled": settled,
        "pending": pending,
        "accuracy": accuracy,
        "odds": average_odds,
        "profit": profit,
        "roi": roi,
        "note": "prospective 1X2 benchmark",
    }


def _required_match(
    text,
    pattern,
    label,
):
    match = re.search(
        pattern,
        text,
        re.MULTILINE,
    )

    if not match:
        raise ValueError(
            f"Unable to parse {label}"
        )

    return match.group(1)


def _optional_match(
    text,
    pattern,
):
    match = re.search(
        pattern,
        text,
        re.MULTILINE,
    )

    return (
        match.group(1)
        if match
        else None
    )


def official_product(text):
    total = int(
        _required_match(
            text,
            r"^total picks:\s*(\d+)\s*$",
            "Official total",
        )
    )

    pending = int(
        _required_match(
            text,
            r"^pending:\s*(\d+)\s*$",
            "Official pending",
        )
    )

    settled = int(
        _required_match(
            text,
            r"^settled:\s*(\d+)\s*$",
            "Official settled",
        )
    )

    void = int(
        _required_match(
            text,
            r"^void:\s*(\d+)\s*$",
            "Official void",
        )
    )

    accuracy = token_float(
        _required_match(
            text,
            r"^accuracy:\s*(\S+)\s*$",
            "Official accuracy",
        )
    )

    odds = token_float(
        _required_match(
            text,
            r"^average odds:\s*(\S+)\s*$",
            "Official odds",
        )
    )

    profit = token_float(
        _required_match(
            text,
            r"^flat-stake profit:\s*([+-]?\d+(?:\.\d+)?)u\s*$",
            "Official profit",
        )
    )

    roi = token_float(
        _required_match(
            text,
            r"^ROI:\s*(\S+)\s*$",
            "Official ROI",
        )
    )

    return {
        "key": "OFFICIAL",
        "focus": "V091_OFFICIAL",
        "total": total,
        "settled": settled,
        "pending": pending,
        "accuracy": accuracy,
        "odds": odds,
        "profit": profit,
        "roi": roi,
        "note": f"void={void}",
    }


def express_msx060_product(text):
    match = re.search(
        r"(?ms)"
        r"^MSX060\s+\|\s+express_1x2_shadow_060_v1\s*$"
        r"(.*?)"
        r"(?=^MSX(?:065|6570|6570D)\s+\||\Z)",
        text,
    )

    if not match:
        raise ValueError(
            "MSX060 section not found"
        )

    section = match.group(0)

    counts = re.search(
        r"^total:\s*(\d+)\s*\|\s*"
        r"pending:\s*(\d+)\s*\|\s*"
        r"settled:\s*(\d+)\s*\|\s*"
        r"void:\s*(\d+)\s*\|\s*"
        r"invalid:\s*(\d+)\s*$",
        section,
        re.MULTILINE,
    )

    if not counts:
        raise ValueError(
            "MSX060 counts not found"
        )

    total = int(
        counts.group(1)
    )
    pending = int(
        counts.group(2)
    )
    settled = int(
        counts.group(3)
    )
    void = int(
        counts.group(4)
    )
    invalid = int(
        counts.group(5)
    )

    hit_value = _optional_match(
        section,
        r"^hit rate:\s*(\S+)\s*$",
    )

    roi_value = _optional_match(
        section,
        r"^ROI:\s*(\S+)\s*$",
    )

    settled_odds = _optional_match(
        section,
        r"^avg settled odds:\s*(\S+)\s*$",
    )

    frozen_odds = _optional_match(
        section,
        r"^avg odds all frozen picks:\s*(\S+)\s*$",
    )

    profit_value = _optional_match(
        section,
        r"^profit:\s*([+-]?\d+(?:\.\d+)?)u\s*$",
    )

    accuracy = (
        token_float(hit_value)
        if hit_value is not None
        else None
    )

    roi = (
        token_float(roi_value)
        if roi_value is not None
        else None
    )

    # Prefer actual settled-price sample.
    # Before the first settlement show frozen combined odds
    # so the product row remains informative.
    odds_value = (
        settled_odds
        if settled_odds is not None
        else frozen_odds
    )

    odds = (
        token_float(odds_value)
        if odds_value is not None
        else None
    )

    profit = (
        token_float(profit_value)
        if profit_value is not None
        else 0.0
    )

    return {
        "key": "EXPRESS",
        "focus": "MSX060",
        "total": total,
        "settled": settled,
        "pending": pending,
        "accuracy": accuracy,
        "odds": odds,
        "profit": profit,
        "roi": roi,
        "note": (
            f"2-leg express; void={void} "
            f"invalid={invalid}"
        ),
    }


def product_status(n):
    # Same sample-size vocabulary, but the unit is explicit:
    # CAND/OFFICIAL = individual picks; EXPRESS = express bets.
    return sample_status(n)



class Command(BaseCommand):
    help = (
        "Compact statistically honest dashboard for active "
        "Magicscore prospective experiments."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--full",
            action="store_true",
            help=(
                "Print complete underlying reports after "
                "the compact dashboard."
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        available = get_commands()
        report_cache = {}
        rows = []

        for spec in STREAMS:
            if spec.command not in available:
                rows.append({
                    "spec": spec,
                    "state": "MISSING",
                    "error": (
                        f"command {spec.command!r} unavailable"
                    ),
                })
                continue

            try:
                if spec.command not in report_cache:
                    report_cache[
                        spec.command
                    ] = capture(
                        spec.command
                    )

                text = report_cache[
                    spec.command
                ]

                policies = PARSERS[
                    spec.parser
                ](
                    text
                )

                focus = policies.get(
                    spec.focus_policy
                )

                raw_n = first_int(
                    text,
                    spec.raw_patterns,
                )

                if (
                    raw_n is None
                    and spec.parser == "m14"
                    and re.search(
                        r"\bno settled rows\b",
                        text,
                        re.IGNORECASE,
                    )
                ):
                    raw_n = 0

                days = first_int(
                    text,
                    spec.days_patterns,
                )

                rows.append({
                    "spec": spec,
                    "state": "OK",
                    "text": text,
                    "policies": policies,
                    "focus": focus,
                    "raw_n": raw_n,
                    "days": days,
                })

            except Exception as exc:
                rows.append({
                    "spec": spec,
                    "state": "ERROR",
                    "error": (
                        f"{type(exc).__name__}: {exc}"
                    ),
                })

        products = []

        # Candidate Outcome v2 — ledger-based, strictly read-only.
        try:
            products.append(
                candidate_v2_product()
            )
        except Exception as exc:
            products.append({
                "key": "CAND_V2",
                "focus": "PRIMARY_140_250",
                "error": (
                    f"{type(exc).__name__}: {exc}"
                ),
            })

        # Product reports reuse their existing canonical commands.
        for (
            key,
            focus,
            command,
            parser,
        ) in (
            (
                "OFFICIAL",
                "V091_OFFICIAL",
                "report_magicscore_official_picks",
                official_product,
            ),
            (
                "EXPRESS",
                "MSX060",
                "report_magicscore_express_shadow",
                express_msx060_product,
            ),
        ):
            if command not in available:
                products.append({
                    "key": key,
                    "focus": focus,
                    "error": (
                        f"command {command!r} unavailable"
                    ),
                })
                continue

            try:
                if command not in report_cache:
                    report_cache[
                        command
                    ] = capture(
                        command
                    )

                products.append(
                    parser(
                        report_cache[
                            command
                        ]
                    )
                )

            except Exception as exc:
                products.append({
                    "key": key,
                    "focus": focus,
                    "error": (
                        f"{type(exc).__name__}: {exc}"
                    ),
                })

        out = self.stdout.write

        out(
            "=" * 122
        )
        out(
            "MAGICSCORE MODEL ARENA — PROSPECTIVE"
        )
        out(
            "=" * 122
        )
        out(
            "Generated: "
            + datetime.now(
                timezone.utc
            ).isoformat()
        )
        out(
            "RAW_N = settled scorer/candidate universe when available."
        )
        out(
            "POLICY_N / STATUS are based only on the explicit frozen focus policy — never on RAW_N."
        )
        out("")

        out(
            f"{'STREAM':<10} "
            f"{'FOCUS':<22} "
            f"{'RAW_N':>6} "
            f"{'POL_N':>6} "
            f"{'ACC':>8} "
            f"{'ODDS':>7} "
            f"{'ROI':>9} "
            f"{'DAYS':>5} "
            f"{'NEXT':>9} "
            f"{'STATUS':<18}"
        )
        out(
            "-" * 122
        )

        for row in rows:
            spec = row[
                "spec"
            ]

            if row[
                "state"
            ] != "OK":
                out(
                    f"{spec.key:<10} "
                    f"{spec.focus_policy:<22} "
                    f"{'-':>6} "
                    f"{'-':>6} "
                    f"{'-':>8} "
                    f"{'-':>7} "
                    f"{'-':>9} "
                    f"{'-':>5} "
                    f"{'-':>9} "
                    f"{row['state']:<18}"
                )
                continue

            focus = row[
                "focus"
            ]

            policy_n = (
                focus[
                    "settled"
                ]
                if focus
                else None
            )

            point = (
                next_checkpoint(
                    policy_n
                )
                if policy_n
                is not None
                else None
            )

            next_text = (
                "-"
                if policy_n is None
                else (
                    "done"
                    if point is None
                    else f"{policy_n}/{point}"
                )
            )

            out(
                f"{spec.key:<10} "
                f"{spec.focus_policy:<22} "
                f"{fmt_int(row['raw_n']):>6} "
                f"{fmt_int(policy_n):>6} "
                f"{fmt_pct(focus['accuracy'] if focus else None):>8} "
                f"{fmt_odds(focus['odds'] if focus else None):>7} "
                f"{fmt_pct(focus['roi'] if focus else None):>9} "
                f"{fmt_int(row['days']):>5} "
                f"{next_text:>9} "
                f"{sample_status(policy_n):<18}"
            )

        out("")
        out(
            "=" * 122
        )
        out(
            "BENCHMARK / PRODUCT"
        )
        out(
            "=" * 122
        )
        out(
            f"{'PRODUCT':<10} "
            f"{'FOCUS':<22} "
            f"{'TOTAL':>7} "
            f"{'SETT':>7} "
            f"{'PEND':>7} "
            f"{'ACC':>8} "
            f"{'ODDS':>7} "
            f"{'ROI':>9} "
            f"{'NEXT':>9} "
            f"{'STATUS':<18}"
        )
        out(
            "-" * 122
        )

        for item in products:
            if "error" in item:
                out(
                    f"{item['key']:<10} "
                    f"{item['focus']:<22} "
                    f"{'-':>7} "
                    f"{'-':>7} "
                    f"{'-':>7} "
                    f"{'-':>8} "
                    f"{'-':>7} "
                    f"{'-':>9} "
                    f"{'-':>9} "
                    f"{'ERROR':<18}"
                )
                continue

            n = item[
                "settled"
            ]

            point = next_checkpoint(
                n
            )

            next_text = (
                "done"
                if point is None
                else f"{n}/{point}"
            )

            out(
                f"{item['key']:<10} "
                f"{item['focus']:<22} "
                f"{item['total']:>7} "
                f"{item['settled']:>7} "
                f"{item['pending']:>7} "
                f"{fmt_pct(item['accuracy']):>8} "
                f"{fmt_odds(item['odds']):>7} "
                f"{fmt_pct(item['roi']):>9} "
                f"{next_text:>9} "
                f"{product_status(n):<18}"
            )

        out("")
        out(
            "CAND_V2 = individual PRIMARY 1X2 predictions at 1.40-2.49."
        )
        out(
            "OFFICIAL = actual prospective Official Picks product layer."
        )
        out(
            "EXPRESS = MSX060 two-leg express; N counts settled express bets, not legs."
        )
        out("")

        out(
            "=" * 122
        )
        out(
            "COMPACT POLICY BOARD"
        )
        out(
            "=" * 122
        )

        board = (
            (
                "M7R",
                (
                    "M7R_EV05",
                    "M7R_EV10",
                ),
            ),
            (
                "M10R",
                (
                    "M10R_EV00",
                    "M10R_EV02",
                    "M10R_EV05",
                    "M10R_EV10",
                ),
            ),
            (
                "M12",
                (
                    "M12_TOP1",
                    "M12_TOP3",
                    "M12_TOP5",
                    "M12_TOP10",
                    "M12_TOP20",
                    "M12_P60",
                    "M12_P65",
                ),
            ),
            (
                "M13U",
                (
                    "M13U_TOP1",
                    "M13U_TOP3",
                    "M13U_TOP5",
                    "M13U_TOP10",
                    "M13U_TOP20",
                    "M13U_P60",
                    "M13U_P65",
                ),
            ),
            (
                "M14",
                (
                    "MARKET_TOP10",
                    "M2B_TOP10",
                    "M14_TOP10",
                    "M14_TOP20",
                    "M14_P65",
                ),
            ),
            (
                "DC",
                (
                    "MARKET_TOP3",
                    "MARKET_TOP5",
                    "MARKET_TOP10",
                    "M15_TOP3",
                    "M15_TOP5",
                    "M15_TOP10",
                ),
            ),
            (
                "XM_V1",
                (
                    "XM_TOP1",
                    "XM_TOP3",
                    "XM_TOP5",
                    "XM_TOP10",
                    "XM_TOP20",
                    "XM_P60",
                ),
            ),
            (
                "XM_V2",
                (
                    "A_BASE TOP3",
                    "A_BASE TOP5",
                    "A_BASE TOP10",
                    "B_DC_MARKET TOP3",
                    "B_DC_MARKET TOP5",
                    "B_DC_MARKET TOP10",
                    "C_DC_M15 TOP3",
                    "C_DC_M15 TOP5",
                    "C_DC_M15 TOP10",
                ),
            ),
        )

        row_by_key = {
            row["spec"].key: row
            for row in rows
            if row["state"] == "OK"
        }

        def policies_for(section):
            if section == "DC":
                return row_by_key.get(
                    "M15",
                    {},
                ).get(
                    "policies",
                    {},
                )

            if section == "XM_V2":
                return row_by_key.get(
                    "XM_A",
                    {},
                ).get(
                    "policies",
                    {},
                )

            return row_by_key.get(
                section,
                {},
            ).get(
                "policies",
                {},
            )

        for section, names in board:
            out("")
            out(
                f"[{section}]"
            )

            policies = policies_for(
                section
            )

            found = False

            for name in names:
                item = policies.get(
                    name
                )

                if item is None:
                    continue

                found = True
                out(
                    compact_policy_line(
                        item
                    )
                )

            if not found:
                out(
                    "No finalized policy rows yet."
                )

        out("")
        out(
            "=" * 122
        )
        out(
            "INTERPRETATION GUARD"
        )
        out(
            "=" * 122
        )
        out(
            "Status always follows the FROZEN POLICY sample, not the larger raw scorer universe."
        )
        out(
            "0-49   TOO EARLY | 50-99 FIRST CHECKPOINT | "
            "100-249 EARLY | 250-499 DEVELOPING | "
            "500-999 MEANINGFUL | 1000+ STRONG SAMPLE"
        )
        out(
            "No model/arm is promoted, rejected or retuned from a one-day or sub-checkpoint result."
        )

        if options[
            "full"
        ]:
            out("")
            out(
                "=" * 122
            )
            out(
                "FULL UNDERLYING REPORTS"
            )
            out(
                "=" * 122
            )

            for command, text in report_cache.items():
                out("")
                out(
                    "#" * 122
                )
                out(
                    f"# {command}"
                )
                out(
                    "#" * 122
                )
                out(
                    text.rstrip()
                )
