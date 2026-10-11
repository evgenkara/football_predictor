#!/usr/bin/env python3

import argparse
import difflib
import io
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


SPORTMONKS_BASE = (
    "https://api.sportmonks.com/v3/football"
)

USER_AGENT = (
    "Magicscore-TeamLogoAudit/1.0"
)


def normalize_name(value):
    value = str(value or "").strip()

    value = unicodedata.normalize(
        "NFKD",
        value,
    )

    value = "".join(
        ch
        for ch in value
        if not unicodedata.combining(ch)
    )

    value = value.casefold()

    value = value.replace("&", " and ")

    value = re.sub(
        r"[^a-z0-9]+",
        " ",
        value,
    )

    return " ".join(value.split())


def name_score(left, right):
    left = normalize_name(left)
    right = normalize_name(right)

    if not left or not right:
        return 0.0

    if left == right:
        return 1.0

    return difflib.SequenceMatcher(
        None,
        left,
        right,
    ).ratio()


def fetch_json(url, timeout=20):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )

    with urllib.request.urlopen(
        request,
        timeout=timeout,
    ) as response:
        return json.loads(
            response.read().decode("utf-8")
        )


def fetch_image_info(url, timeout=15):
    if not url:
        return {
            "ok": False,
            "reason": "no_url",
        }

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "image/*",
        },
    )

    try:
        with urllib.request.urlopen(
            request,
            timeout=timeout,
        ) as response:
            body = response.read(
                2 * 1024 * 1024
            )

            content_type = (
                response.headers
                .get("Content-Type", "")
                .split(";")[0]
                .strip()
                .lower()
            )

    except Exception as exc:
        return {
            "ok": False,
            "reason": (
                f"{type(exc).__name__}: {exc}"
            ),
        }

    if not content_type.startswith("image/"):
        return {
            "ok": False,
            "reason": (
                f"content_type={content_type}"
            ),
        }

    result = {
        "ok": True,
        "content_type": content_type,
        "bytes": len(body),
        "width": None,
        "height": None,
    }

    # Pillow is optional. The audit still works without it.
    try:
        from PIL import Image

        with Image.open(
            io.BytesIO(body)
        ) as image:
            result["width"] = image.width
            result["height"] = image.height

    except Exception:
        pass

    if len(body) < 700:
        result["ok"] = False
        result["reason"] = "suspiciously_small"

    return result


def export_problem_teams(args):
    project_root = Path(
        args.project_root
    ).resolve()

    sys.path.insert(
        0,
        str(project_root),
    )

    settings_module = args.settings

    if not settings_module:
        manage_py = project_root / "manage.py"

        manage_text = manage_py.read_text(
            encoding="utf-8"
        )

        import re

        match = re.search(
            r'DJANGO_SETTINGS_MODULE["\']\s*,\s*["\']([^"\']+)["\']',
            manage_text,
        )

        if not match:
            raise SystemExit(
                "Could not detect DJANGO_SETTINGS_MODULE "
                "from manage.py"
            )

        settings_module = match.group(1)

    os.environ.setdefault(
        "DJANGO_SETTINGS_MODULE",
        settings_module,
    )

    print(
        "DJANGO_SETTINGS_MODULE:",
        settings_module,
    )

    import django

    django.setup()

    from football.models import (
        ExternalTeamId,
    )

    registry_path = (
        project_root
        / "web"
        / "data"
        / "unavailable_team_logos.json"
    )

    bad_ids = {
        str(value)
        for value in json.loads(
            registry_path.read_text(
                encoding="utf-8"
            )
        )
    }

    mappings = (
        ExternalTeamId.objects
        .filter(
            provider="api_football",
            external_id__in=bad_ids,
        )
        .select_related("team")
        .order_by(
            "team__name",
            "external_id",
        )
    )

    rows = []

    found_ids = set()

    for mapping in mappings:
        external_id = str(
            mapping.external_id
        )

        found_ids.add(external_id)

        rows.append({
            "canonical_team_id": (
                mapping.team_id
            ),
            "name": (
                mapping.team.name
            ),
            "api_football_id": (
                external_id
            ),
        })

    for missing_id in sorted(
        bad_ids - found_ids,
        key=lambda value: int(value),
    ):
        rows.append({
            "canonical_team_id": None,
            "name": None,
            "api_football_id": (
                missing_id
            ),
        })

    output = Path(args.output)

    output.write_text(
        json.dumps(
            rows,
            ensure_ascii=False,
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )

    print(
        "PROBLEM_IDS:",
        len(bad_ids),
    )

    print(
        "MAPPED_TEAMS:",
        sum(
            1
            for row in rows
            if row["name"]
        ),
    )

    print(
        "UNMAPPED_IDS:",
        sum(
            1
            for row in rows
            if not row["name"]
        ),
    )

    print(
        "OUTPUT:",
        output,
    )


def choose_candidate(
    source_name,
    candidates,
):
    ranked = []

    for candidate in candidates:
        candidate_name = (
            candidate.get("name")
        )

        score = name_score(
            source_name,
            candidate_name,
        )

        ranked.append(
            (
                score,
                candidate,
            )
        )

    ranked.sort(
        key=lambda item: item[0],
        reverse=True,
    )

    if not ranked:
        return None, 0.0

    return ranked[0][1], ranked[0][0]


def scan_sportmonks(args):
    token = os.environ.get(
        "SPORTMONKS_TOKEN"
    )

    token_source = "environment"

    if not token:
        env_candidates = [
            Path.cwd() / ".env",
            Path(__file__).resolve().parent.parent / ".env",
        ]

        for env_path in env_candidates:
            if not env_path.is_file():
                continue

            for raw_line in env_path.read_text(
                encoding="utf-8"
            ).splitlines():

                line = raw_line.strip()

                if (
                    not line
                    or line.startswith("#")
                ):
                    continue

                if line.startswith("export "):
                    line = line[7:].lstrip()

                if "=" not in line:
                    continue

                key, value = line.split(
                    "=",
                    1,
                )

                if key.strip() != "SPORTMONKS_TOKEN":
                    continue

                value = value.strip()

                if (
                    len(value) >= 2
                    and value[0] == value[-1]
                    and value[0] in {"'", '"'}
                ):
                    value = value[1:-1]

                if value:
                    token = value
                    token_source = str(env_path)
                    break

            if token:
                break

    if not token:
        raise SystemExit(
            "SPORTMONKS_TOKEN was not found "
            "in environment or project .env"
        )

    print(
        "SPORTMONKS_TOKEN: OK",
        f"(source: {token_source})",
    )

    source = json.loads(
        Path(args.input).read_text(
            encoding="utf-8"
        )
    )

    results = []

    counters = {
        "total": 0,
        "searched": 0,
        "strong_match": 0,
        "possible_match": 0,
        "no_match": 0,
        "no_name": 0,
        "sportmonks_placeholder": 0,
        "usable_logo": 0,
        "good_resolution": 0,
        "request_error": 0,
    }

    for index, row in enumerate(
        source,
        start=1,
    ):
        counters["total"] += 1

        name = str(
            row.get("name") or ""
        ).strip()

        result = dict(row)

        result.update({
            "sportmonks": None,
            "match_score": 0.0,
            "classification": None,
            "image": None,
            "error": None,
        })

        if not name:
            counters["no_name"] += 1
            result["classification"] = (
                "no_name"
            )
            results.append(result)
            continue

        encoded_name = urllib.parse.quote(
            name,
            safe="",
        )

        query = urllib.parse.urlencode({
            "api_token": token,
            "select": (
                "id,name,image_path,"
                "placeholder,country_id"
            ),
            "per_page": 20,
        })

        url = (
            f"{SPORTMONKS_BASE}"
            f"/teams/search/{encoded_name}"
            f"?{query}"
        )

        print(
            f"[{index:03d}/{len(source):03d}]",
            name,
            "...",
            flush=True,
        )

        try:
            payload = fetch_json(
                url,
                timeout=args.timeout,
            )

            counters["searched"] += 1

        except Exception as exc:
            counters[
                "request_error"
            ] += 1

            result["classification"] = (
                "request_error"
            )

            result["error"] = (
                f"{type(exc).__name__}: "
                f"{exc}"
            )

            results.append(result)

            time.sleep(args.interval)
            continue

        candidates = (
            payload.get("data")
            if isinstance(
                payload,
                dict,
            )
            else []
        ) or []

        candidate, score = (
            choose_candidate(
                name,
                candidates,
            )
        )

        result["match_score"] = round(
            score,
            4,
        )

        if not candidate:
            counters["no_match"] += 1

            result["classification"] = (
                "no_match"
            )

            results.append(result)

            time.sleep(args.interval)
            continue

        result["sportmonks"] = {
            "id": candidate.get("id"),
            "name": candidate.get("name"),
            "country_id": (
                candidate.get("country_id")
            ),
            "image_path": (
                candidate.get("image_path")
            ),
            "placeholder": bool(
                candidate.get(
                    "placeholder",
                    False,
                )
            ),
        }

        if score >= args.strong_score:
            counters[
                "strong_match"
            ] += 1
            classification = "strong_match"

        elif score >= args.possible_score:
            counters[
                "possible_match"
            ] += 1
            classification = "possible_match"

        else:
            counters["no_match"] += 1
            classification = "weak_match"

        if candidate.get(
            "placeholder",
            False,
        ):
            counters[
                "sportmonks_placeholder"
            ] += 1

            result["classification"] = (
                "provider_placeholder"
            )

            results.append(result)

            time.sleep(args.interval)
            continue

        image_path = candidate.get(
            "image_path"
        )

        image_info = fetch_image_info(
            image_path,
            timeout=args.timeout,
        )

        result["image"] = image_info

        if image_info.get("ok"):
            counters[
                "usable_logo"
            ] += 1

            width = image_info.get(
                "width"
            )

            height = image_info.get(
                "height"
            )

            if (
                isinstance(width, int)
                and isinstance(height, int)
                and width >= args.min_size
                and height >= args.min_size
            ):
                counters[
                    "good_resolution"
                ] += 1

                classification = (
                    "good_logo"
                )

            else:
                classification = (
                    "usable_logo"
                )

        else:
            classification = (
                "bad_image"
            )

        result["classification"] = (
            classification
        )

        results.append(result)

        time.sleep(args.interval)

    output = Path(args.output)

    output.write_text(
        json.dumps(
            {
                "summary": counters,
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )

    print()
    print(
        "=" * 72
    )

    for key, value in counters.items():
        print(
            f"{key:24s}",
            value,
        )

    print(
        "=" * 72
    )

    print(
        "OUTPUT:",
        output,
    )

    candidates = [
        item
        for item in results
        if item.get(
            "classification"
        ) in {
            "good_logo",
            "usable_logo",
        }
        and item.get(
            "match_score",
            0,
        ) >= args.strong_score
    ]

    print(
        "STRONG USABLE CANDIDATES:",
        len(candidates),
    )

    print()
    print(
        "TOP CANDIDATES:"
    )

    for item in candidates[:40]:
        sm = item["sportmonks"]

        image = (
            item.get("image")
            or {}
        )

        size = ""

        if (
            image.get("width")
            and image.get("height")
        ):
            size = (
                f'{image["width"]}'
                f'x{image["height"]}'
            )

        print(
            f'{item["api_football_id"]:>7}',
            f'{item["match_score"]:.3f}',
            repr(item["name"]),
            "=>",
            repr(sm["name"]),
            f'SM={sm["id"]}',
            size,
            sm["image_path"],
        )


def build_parser():
    parser = argparse.ArgumentParser(
        description=(
            "Read-only Sportmonks team "
            "logo coverage audit."
        )
    )

    sub = parser.add_subparsers(
        dest="command",
        required=True,
    )

    export = sub.add_parser(
        "export",
    )

    export.add_argument(
        "--project-root",
        default=".",
    )

    export.add_argument(
        "--settings",
        default=None,
    )

    export.add_argument(
        "--output",
        default=(
            "/tmp/"
            "magicscore_problem_teams.json"
        ),
    )

    export.set_defaults(
        handler=export_problem_teams,
    )

    scan = sub.add_parser(
        "scan",
    )

    scan.add_argument(
        "--input",
        required=True,
    )

    scan.add_argument(
        "--output",
        default=(
            "/tmp/"
            "magicscore_sportmonks_"
            "logo_audit.json"
        ),
    )

    scan.add_argument(
        "--interval",
        type=float,
        default=0.35,
    )

    scan.add_argument(
        "--timeout",
        type=int,
        default=20,
    )

    scan.add_argument(
        "--strong-score",
        type=float,
        default=0.90,
    )

    scan.add_argument(
        "--possible-score",
        type=float,
        default=0.72,
    )

    scan.add_argument(
        "--min-size",
        type=int,
        default=128,
    )

    scan.set_defaults(
        handler=scan_sportmonks,
    )

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    args.handler(args)


if __name__ == "__main__":
    main()
