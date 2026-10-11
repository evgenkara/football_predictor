#!/usr/bin/env python3

import argparse
import difflib
import json
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path


WIKIDATA_API = "https://www.wikidata.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"

USER_AGENT = (
    "Magicscore-TeamLogoAudit/1.0 "
    "(football data quality audit)"
)

MIN_REQUEST_INTERVAL = 1.25
_last_request_at = 0.0


def normalize(value):
    value = unicodedata.normalize(
        "NFKD",
        str(value or ""),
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


def similarity(a, b):
    a = normalize(a)
    b = normalize(b)

    if not a or not b:
        return 0.0

    if a == b:
        return 1.0

    return difflib.SequenceMatcher(
        None,
        a,
        b,
    ).ratio()


def get_json(
    base,
    params,
    timeout=20,
    max_attempts=7,
):
    global _last_request_at

    url = (
        base
        + "?"
        + urllib.parse.urlencode(params)
    )

    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )

    retryable = {
        429,
        500,
        502,
        503,
        504,
    }

    for attempt in range(
        1,
        max_attempts + 1,
    ):
        now = time.monotonic()

        wait = (
            MIN_REQUEST_INTERVAL
            - (now - _last_request_at)
        )

        if wait > 0:
            time.sleep(wait)

        try:
            _last_request_at = time.monotonic()

            with urllib.request.urlopen(
                req,
                timeout=timeout,
            ) as response:
                return json.loads(
                    response.read().decode(
                        "utf-8"
                    )
                )

        except urllib.error.HTTPError as exc:
            if (
                exc.code not in retryable
                or attempt >= max_attempts
            ):
                raise

            retry_after = (
                exc.headers.get("Retry-After")
                if exc.headers
                else None
            )

            try:
                delay = float(retry_after)
            except (
                TypeError,
                ValueError,
            ):
                delay = min(
                    60.0,
                    4.0 * (2 ** (attempt - 1)),
                )

            print(
                f"  HTTP {exc.code}; "
                f"retry {attempt}/{max_attempts} "
                f"in {delay:.1f}s",
                flush=True,
            )

            time.sleep(delay)

        except (
            urllib.error.URLError,
            TimeoutError,
        ):
            if attempt >= max_attempts:
                raise

            delay = min(
                30.0,
                2.0 * (2 ** (attempt - 1)),
            )

            print(
                "  network retry "
                f"{attempt}/{max_attempts} "
                f"in {delay:.1f}s",
                flush=True,
            )

            time.sleep(delay)

    raise RuntimeError(
        "HTTP retry loop exhausted"
    )


def search_wikidata(name, limit=8):
    payload = get_json(
        WIKIDATA_API,
        {
            "action": "wbsearchentities",
            "search": name,
            "language": "en",
            "uselang": "en",
            "type": "item",
            "limit": limit,
            "format": "json",
        },
    )

    return payload.get("search") or []


def get_entities(ids):
    if not ids:
        return {}

    payload = get_json(
        WIKIDATA_API,
        {
            "action": "wbgetentities",
            "ids": "|".join(ids),
            "props": "claims|labels|descriptions",
            "languages": "en",
            "format": "json",
        },
    )

    return payload.get("entities") or {}


def claim_commons_filename(entity, prop="P154"):
    claims = (
        entity.get("claims", {})
        .get(prop, [])
    )

    for claim in claims:
        try:
            value = (
                claim["mainsnak"]
                ["datavalue"]
                ["value"]
            )
        except (
            KeyError,
            TypeError,
        ):
            continue

        if value:
            return value

    return None


def commons_info(filename):
    if not filename:
        return None

    payload = get_json(
        COMMONS_API,
        {
            "action": "query",
            "titles": f"File:{filename}",
            "prop": "imageinfo",
            "iiprop": (
                "url|size|mime|extmetadata"
            ),
            "iiurlwidth": 512,
            "format": "json",
        },
    )

    pages = (
        payload.get("query", {})
        .get("pages", {})
    )

    for page in pages.values():
        infos = page.get("imageinfo") or []

        if not infos:
            continue

        info = infos[0]
        metadata = (
            info.get("extmetadata")
            or {}
        )

        def meta(name):
            value = metadata.get(name)
            if isinstance(value, dict):
                return value.get("value")
            return None

        return {
            "url": info.get("url"),
            "thumburl": info.get("thumburl"),
            "width": info.get("width"),
            "height": info.get("height"),
            "mime": info.get("mime"),
            "license": meta("LicenseShortName"),
            "license_url": meta("LicenseUrl"),
            "artist": meta("Artist"),
            "credit": meta("Credit"),
        }

    return None


def description_bonus(description):
    text = normalize(description)

    if not text:
        return 0.0

    bonus = 0.0

    football_words = {
        "football",
        "soccer",
        "association football",
    }

    if any(
        word in text
        for word in football_words
    ):
        bonus += 0.08

    if "club" in text:
        bonus += 0.03

    return bonus


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--input",
        required=True,
    )

    parser.add_argument(
        "--output",
        default=(
            "/tmp/"
            "magicscore_wikidata_logo_audit.json"
        ),
    )

    parser.add_argument(
        "--interval",
        type=float,
        default=0.30,
    )

    parser.add_argument(
        "--min-score",
        type=float,
        default=0.82,
    )

    args = parser.parse_args()

    rows = json.loads(
        Path(args.input).read_text(
            encoding="utf-8"
        )
    )

    results = []

    summary = {
        "total": len(rows),
        "search_hits": 0,
        "logo_candidates": 0,
        "strong_candidates": 0,
        "commons_resolved": 0,
        "no_search_result": 0,
        "no_logo": 0,
        "errors": 0,
    }

    for index, row in enumerate(
        rows,
        start=1,
    ):
        name = row["name"]

        print(
            f"[{index:03d}/{len(rows):03d}]",
            name,
            "...",
            flush=True,
        )

        result = dict(row)

        result.update({
            "wikidata": None,
            "score": 0.0,
            "commons": None,
            "classification": None,
            "error": None,
        })

        try:
            hits = search_wikidata(name)

            if not hits:
                summary["no_search_result"] += 1
                result["classification"] = (
                    "no_search_result"
                )
                results.append(result)
                time.sleep(args.interval)
                continue

            summary["search_hits"] += 1

            ids = [
                hit["id"]
                for hit in hits
                if hit.get("id")
            ]

            entities = get_entities(ids)

            candidates = []

            for hit in hits:
                qid = hit.get("id")
                entity = entities.get(qid, {})

                label = (
                    hit.get("label")
                    or entity.get(
                        "labels", {}
                    ).get(
                        "en", {}
                    ).get("value")
                )

                description = (
                    hit.get("description")
                    or entity.get(
                        "descriptions", {}
                    ).get(
                        "en", {}
                    ).get("value")
                    or ""
                )

                logo = claim_commons_filename(
                    entity,
                    "P154",
                )

                score = similarity(
                    name,
                    label,
                )

                score += (
                    description_bonus(
                        description
                    )
                )

                score = min(score, 1.0)

                candidates.append({
                    "id": qid,
                    "label": label,
                    "description": description,
                    "logo": logo,
                    "score": round(
                        score,
                        4,
                    ),
                })

            candidates.sort(
                key=lambda c: (
                    bool(c["logo"]),
                    c["score"],
                ),
                reverse=True,
            )

            with_logo = [
                candidate
                for candidate in candidates
                if candidate["logo"]
            ]

            if not with_logo:
                summary["no_logo"] += 1

                result["wikidata"] = (
                    candidates[0]
                    if candidates
                    else None
                )

                result["classification"] = (
                    "search_hit_no_logo"
                )

                results.append(result)
                time.sleep(args.interval)
                continue

            summary[
                "logo_candidates"
            ] += 1

            best = max(
                with_logo,
                key=lambda c: c["score"],
            )

            result["wikidata"] = best
            result["score"] = best["score"]

            if best["score"] < args.min_score:
                result["classification"] = (
                    "manual_review"
                )
                results.append(result)
                time.sleep(args.interval)
                continue

            summary[
                "strong_candidates"
            ] += 1

            info = commons_info(
                best["logo"]
            )

            result["commons"] = info

            if info and (
                info.get("url")
                or info.get("thumburl")
            ):
                summary[
                    "commons_resolved"
                ] += 1

                result["classification"] = (
                    "strong_logo_candidate"
                )
            else:
                result["classification"] = (
                    "commons_unresolved"
                )

        except Exception as exc:
            summary["errors"] += 1

            result["classification"] = (
                "request_error"
            )

            result["error"] = (
                f"{type(exc).__name__}: {exc}"
            )

        results.append(result)

        time.sleep(args.interval)

    output = Path(args.output)

    output.write_text(
        json.dumps(
            {
                "summary": summary,
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )

    print()
    print("=" * 72)

    for key, value in summary.items():
        print(
            f"{key:24s}",
            value,
        )

    print("=" * 72)

    print(
        "OUTPUT:",
        output,
    )

    print()
    print(
        "STRONG LOGO CANDIDATES:"
    )

    for item in results:
        if (
            item["classification"]
            != "strong_logo_candidate"
        ):
            continue

        wd = item["wikidata"]
        commons = item["commons"] or {}

        print(
            f'{item["api_football_id"]:>7}',
            f'{item["score"]:.3f}',
            repr(item["name"]),
            "=>",
            wd["id"],
            repr(wd["label"]),
            "|",
            wd["logo"],
            "|",
            commons.get("license"),
        )


if __name__ == "__main__":
    main()
