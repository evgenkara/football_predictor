from __future__ import annotations

import hashlib
import re
import time
from collections import Counter
from html.parser import HTMLParser
from urllib.request import Request, urlopen

from django.core.management.base import BaseCommand
from django.utils import timezone

from provider_data.models import (
    Provider,
    ProviderFetchRun,
    ProviderMatchLink,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
)
from provider_data.raw_storage import (
    load_snapshot_html,
    store_html_gzip,
)


BASE_URL = (
    "https://data.j-league.or.jp/"
    "SFMS02/?match_card_id={card_id}"
)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 "
    "Chrome/140 Safari/537.36"
)

POSITIONS = {
    "GK",
    "DF",
    "MF",
    "FW",
}

NUMBER_RE = re.compile(
    r"^-?\d+(?:\.\d+)?$"
)


class StructuralParser(HTMLParser):
    def __init__(self):
        super().__init__()

        self.skip_depth = 0

        self.tokens = []

        self.heading_tag = None
        self.heading_buf = []
        self.headings = []

        self.current_section = ""

        self.in_row = False
        self.row = []

        self.in_cell = False
        self.cell = []

        self.section_rows = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()

        if tag in {
            "script",
            "style",
        }:
            self.skip_depth += 1
            return

        if self.skip_depth:
            return

        if tag in {
            "h3",
            "h4",
        }:
            self.heading_tag = tag
            self.heading_buf = []

        elif tag == "tr":
            self.in_row = True
            self.row = []

        elif (
            tag in {
                "td",
                "th",
            }
            and self.in_row
        ):
            self.in_cell = True
            self.cell = []

    def handle_data(self, data):
        if self.skip_depth:
            return

        text = " ".join(
            data.split()
        )

        if not text:
            return

        self.tokens.append(
            text
        )

        if self.heading_tag:
            self.heading_buf.append(
                text
            )

        if self.in_cell:
            self.cell.append(
                text
            )

    def handle_endtag(self, tag):
        tag = tag.lower()

        if tag in {
            "script",
            "style",
        }:
            if self.skip_depth:
                self.skip_depth -= 1
            return

        if self.skip_depth:
            return

        if (
            self.heading_tag
            and tag == self.heading_tag
        ):
            heading = " ".join(
                self.heading_buf
            ).strip()

            if heading:
                self.headings.append(
                    (
                        self.heading_tag,
                        heading,
                    )
                )

                if self.heading_tag == "h4":
                    self.current_section = (
                        heading
                    )

            self.heading_tag = None
            self.heading_buf = []

        elif (
            tag in {
                "td",
                "th",
            }
            and self.in_cell
        ):
            value = " ".join(
                self.cell
            ).strip()

            self.row.append(
                value
            )

            self.in_cell = False
            self.cell = []

        elif (
            tag == "tr"
            and self.in_row
        ):
            if self.row:
                self.section_rows.append(
                    (
                        self.current_section,
                        tuple(self.row),
                    )
                )

            self.in_row = False
            self.row = []


def is_number(value):
    value = (
        value
        .replace(",", "")
        .replace("%", "")
        .strip()
    )

    return bool(
        NUMBER_RE.fullmatch(
            value
        )
    )


def numeric_value(value):
    value = (
        value
        .replace(",", "")
        .replace("%", "")
        .strip()
    )

    try:
        number = float(value)
    except Exception:
        return None

    if number.is_integer():
        return int(number)

    return number


def neighboring_stat(tokens, label):
    for index, token in enumerate(
        tokens
    ):
        if token != label:
            continue

        home = None
        away = None

        for i in range(
            index - 1,
            max(-1, index - 8),
            -1,
        ):
            if is_number(tokens[i]):
                home = numeric_value(
                    tokens[i]
                )
                break

        for i in range(
            index + 1,
            min(
                len(tokens),
                index + 8,
            ),
        ):
            if is_number(tokens[i]):
                away = numeric_value(
                    tokens[i]
                )
                break

        if (
            home is not None
            and away is not None
        ):
            return (
                home,
                away,
            )

    return None


def player_rows(rows, section):
    result = set()

    for row_section, cells in rows:
        if row_section != section:
            continue

        if not cells:
            continue

        position = next(
            (
                cell
                for cell in cells
                if cell in POSITIONS
            ),
            None,
        )

        if position is None:
            continue

        result.add(
            cells
        )

    return result


def event_rows(rows, section):
    result = set()

    for row_section, cells in rows:
        if row_section != section:
            continue

        joined = " ".join(
            cells
        ).strip()

        if not joined:
            continue

        # Ignore common table headers.
        if (
            "POSITION" in joined
            or "NUMBER" in joined
            or "NAME" in joined
        ):
            continue

        result.add(
            cells
        )

    return result


def parse_structure(html):
    parser = StructuralParser()
    parser.feed(html)

    starters = player_rows(
        parser.section_rows,
        "先発",
    )

    bench = player_rows(
        parser.section_rows,
        "控え",
    )

    substitutions = event_rows(
        parser.section_rows,
        "交代",
    )

    yellows = event_rows(
        parser.section_rows,
        "警告",
    )

    reds = (
        event_rows(
            parser.section_rows,
            "退場",
        )
        |
        event_rows(
            parser.section_rows,
            "退場者",
        )
    )

    stats = {
        "SH": neighboring_stat(
            parser.tokens,
            "SH",
        ),
        "CK": neighboring_stat(
            parser.tokens,
            "CK",
        ),
        "FK": neighboring_stat(
            parser.tokens,
            "FK",
        ),
    }

    headings = Counter(
        heading
        for tag, heading
        in parser.headings
        if tag == "h4"
    )

    structure_ok = (
        len(starters) == 22
        and len(bench) >= 14
        and all(
            stats[key] is not None
            for key in (
                "SH",
                "CK",
                "FK",
            )
        )
    )

    return {
        "starters": len(starters),
        "bench": len(bench),
        "substitution_rows": (
            len(substitutions)
        ),
        "yellow_rows": len(yellows),
        "red_rows": len(reds),
        "stats": stats,
        "heading_counts": {
            key: headings[key]
            for key in (
                "先発",
                "控え",
                "交代",
                "警告",
                "退場",
            )
            if headings[key]
        },
        "structure_ok": (
            structure_ok
        ),
    }


def fetch(url, timeout):
    request = Request(
        url,
        headers={
            "User-Agent": (
                USER_AGENT
            ),
            "Accept": (
                "text/html,"
                "application/xhtml+xml,"
                "application/xml;q=0.9,"
                "*/*;q=0.8"
            ),
            "Accept-Language": (
                "ja,en;q=0.8"
            ),
            "Accept-Encoding": (
                "identity"
            ),
        },
    )

    with urlopen(
        request,
        timeout=timeout,
    ) as response:
        raw = response.read()

        headers = {}

        for key in (
            "Content-Type",
            "Last-Modified",
            "ETag",
            "Cache-Control",
        ):
            value = (
                response.headers.get(
                    key
                )
            )

            if value:
                headers[key] = value

        return (
            raw,
            int(
                getattr(
                    response,
                    "status",
                    200,
                )
            ),
            response.geturl(),
            headers,
        )


class Command(BaseCommand):
    help = (
        "Probe five official J.League "
        "SFMS02 detail pages across "
        "a resolved season."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--year",
            type=int,
            default=2025,
        )

        parser.add_argument(
            "--competition-frame",
            default="3",
        )

        parser.add_argument(
            "--sleep",
            type=float,
            default=1.0,
        )

        parser.add_argument(
            "--timeout",
            type=int,
            default=30,
        )

        parser.add_argument(
            "--force",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **opts,
    ):
        year = opts["year"]

        provider = (
            Provider.objects.get(
                slug=(
                    "jleague_official"
                )
            )
        )

        external_tournament_id = (
            "data:competition_frame:"
            + opts[
                "competition_frame"
            ]
        )

        links = list(
            ProviderMatchLink.objects
            .filter(
                provider=provider,
                is_safe=True,
                external_match_id__startswith=(
                    "data:match_card:"
                ),
                external_tournament_id=(
                    external_tournament_id
                ),
                source_kickoff__year=year,
            )
            .select_related(
                "match",
                "match__home_team",
                "match__away_team",
            )
            .order_by(
                "source_kickoff",
                "id",
            )
        )

        if len(links) < 5:
            raise RuntimeError(
                "Need at least five "
                "resolved matches."
            )

        indexes = sorted({
            0,
            len(links) // 4,
            len(links) // 2,
            (
                3 * len(links)
            ) // 4,
            len(links) - 1,
        })

        sample = [
            links[index]
            for index in indexes
        ]

        run = (
            ProviderFetchRun.objects
            .create(
                provider=provider,
                capability="lineups",
                scope_key=(
                    "data_detail_probe:"
                    f"{year}:"
                    f"{opts['competition_frame']}"
                ),
                scope={
                    "surface": "SFMS02",
                    "year": year,
                    "competition_frame_id": (
                        opts[
                            "competition_frame"
                        ]
                    ),
                    "sample_size": (
                        len(sample)
                    ),
                    "sample_indexes": (
                        indexes
                    ),
                },
                status="running",
                request_count=0,
                success_count=0,
                empty_count=0,
                error_count=0,
                metadata={
                    "probe": (
                        "structural_v1"
                    ),
                },
            )
        )

        request_count = 0
        success_count = 0
        error_count = 0

        results = []

        print("=" * 120)
        print(
            "J.LEAGUE SFMS02 "
            "STRUCTURAL PROBE"
        )
        print("=" * 120)

        print(
            "season links:",
            len(links),
        )
        print(
            "sample indexes:",
            indexes,
        )
        print()

        for number, link in enumerate(
            sample,
            start=1,
        ):
            card_id = (
                link.external_match_id
                .rsplit(
                    ":",
                    1,
                )[1]
            )

            request_key = (
                "data_detail:"
                f"match_card:{card_id}"
            )

            snapshot = (
                ProviderRawSnapshot.objects
                .filter(
                    provider=provider,
                    request_key=(
                        request_key
                    ),
                    semantic_status=(
                        "success"
                    ),
                )
                .order_by("-id")
                .first()
            )

            source = "CACHE"

            try:
                if (
                    snapshot is None
                    or opts["force"]
                ):
                    url = BASE_URL.format(
                        card_id=card_id
                    )

                    (
                        raw,
                        http_status,
                        final_url,
                        headers,
                    ) = fetch(
                        url,
                        opts["timeout"],
                    )

                    request_count += 1

                    sha = (
                        hashlib.sha256(
                            raw
                        ).hexdigest()
                    )

                    payload_ref, compressed = (
                        store_html_gzip(
                            provider_slug=(
                                provider.slug
                            ),
                            external_match_id=(
                                f"detail:"
                                f"{year}:"
                                f"match_card:"
                                f"{card_id}"
                            ),
                            raw=raw,
                            content_sha256=sha,
                        )
                    )

                    html = raw.decode(
                        "utf-8",
                        errors="replace",
                    )

                    probe = (
                        parse_structure(
                            html
                        )
                    )

                    snapshot = (
                        ProviderRawSnapshot.objects
                        .create(
                            provider=provider,
                            fetch_run=run,
                            capability=(
                                "lineups"
                            ),
                            phase=(
                                "postmatch"
                            ),
                            endpoint=(
                                final_url
                            ),
                            request_key=(
                                request_key
                            ),
                            request_params={
                                "match_card_id": (
                                    card_id
                                ),
                            },
                            external_match_id=(
                                link.external_match_id
                            ),
                            external_team_id="",
                            external_tournament_id=(
                                external_tournament_id
                            ),
                            external_player_id="",
                            source_event_time=(
                                link.source_kickoff
                            ),
                            fetched_at=(
                                timezone.now()
                            ),
                            http_status=(
                                http_status
                            ),
                            semantic_status=(
                                "success"
                            ),
                            payload={
                                "surface": (
                                    "SFMS02"
                                ),
                                "probe": probe,
                                "canonical_match_id": (
                                    link.match_id
                                ),
                                "raw_html_embedded": (
                                    False
                                ),
                            },
                            payload_ref=(
                                payload_ref
                            ),
                            payload_size_bytes=(
                                len(raw)
                            ),
                            content_sha256=(
                                sha
                            ),
                            response_headers=(
                                headers
                            ),
                            collector_version=(
                                "jleague_"
                                "sfms02_probe_v1"
                            ),
                            schema_version="1",
                            metadata={
                                "official_surface": (
                                    "data.j-league."
                                    "or.jp"
                                ),
                                "storage": (
                                    "gzip_file_v1"
                                ),
                                "compressed_"
                                "size_bytes": (
                                    compressed
                                ),
                                "probe_only": (
                                    True
                                ),
                            },
                        )
                    )

                    source = "HTTP"

                else:
                    html = (
                        load_snapshot_html(
                            snapshot
                        )
                    )

                    probe = (
                        parse_structure(
                            html
                        )
                    )

                success_count += 1

                lineups_status = (
                    "success"
                    if (
                        probe[
                            "starters"
                        ] == 22
                        and probe[
                            "bench"
                        ] >= 14
                    )
                    else "partial"
                )

                (
                    ProviderSnapshotCapability
                    .objects
                    .update_or_create(
                        snapshot=snapshot,
                        capability="lineups",
                        defaults={
                            "semantic_status": (
                                lineups_status
                            ),
                            "item_count": (
                                probe[
                                    "starters"
                                ]
                                + probe[
                                    "bench"
                                ]
                            ),
                            "quality_score": (
                                1.0
                                if (
                                    lineups_status
                                    == "success"
                                )
                                else 0.6
                            ),
                            "metadata": {
                                "probe_only": (
                                    True
                                ),
                                "starters": (
                                    probe[
                                        "starters"
                                    ]
                                ),
                                "bench": (
                                    probe[
                                        "bench"
                                    ]
                                ),
                            },
                        },
                    )
                )

                stats_ok = all(
                    probe["stats"][x]
                    is not None
                    for x in (
                        "SH",
                        "CK",
                        "FK",
                    )
                )

                (
                    ProviderSnapshotCapability
                    .objects
                    .update_or_create(
                        snapshot=snapshot,
                        capability=(
                            "team_match_stats"
                        ),
                        defaults={
                            "semantic_status": (
                                "success"
                                if stats_ok
                                else "partial"
                            ),
                            "item_count": (
                                sum(
                                    probe[
                                        "stats"
                                    ][x]
                                    is not None
                                    for x in (
                                        "SH",
                                        "CK",
                                        "FK",
                                    )
                                )
                            ),
                            "quality_score": (
                                1.0
                                if stats_ok
                                else 0.5
                            ),
                            "metadata": {
                                "probe_only": (
                                    True
                                ),
                                "metrics": (
                                    probe[
                                        "stats"
                                    ]
                                ),
                            },
                        },
                    )
                )

                event_count = (
                    probe[
                        "substitution_rows"
                    ]
                    + probe[
                        "yellow_rows"
                    ]
                    + probe[
                        "red_rows"
                    ]
                )

                (
                    ProviderSnapshotCapability
                    .objects
                    .update_or_create(
                        snapshot=snapshot,
                        capability="events",
                        defaults={
                            "semantic_status": (
                                "partial"
                            ),
                            "item_count": (
                                event_count
                            ),
                            "quality_score": 0.7,
                            "metadata": {
                                "probe_only": True,
                                "substitution_rows": (
                                    probe[
                                        "substitution_rows"
                                    ]
                                ),
                                "yellow_rows": (
                                    probe[
                                        "yellow_rows"
                                    ]
                                ),
                                "red_rows": (
                                    probe[
                                        "red_rows"
                                    ]
                                ),
                            },
                        },
                    )
                )

                results.append(
                    probe[
                        "structure_ok"
                    ]
                )

                print(
                    f"[{number}/"
                    f"{len(sample)}] "
                    f"{link.external_match_id} "
                    f"{source}"
                )

                print(
                    "   canonical:",
                    link.match_id,
                    link.match.home_team.name,
                    "-",
                    link.match.away_team.name,
                )

                print(
                    "   kickoff:",
                    link.source_kickoff,
                )

                print(
                    "   snapshot:",
                    snapshot.id,
                )

                print(
                    "   starters:",
                    probe["starters"],
                    "bench:",
                    probe["bench"],
                )

                print(
                    "   substitutions:",
                    probe[
                        "substitution_rows"
                    ],
                    "yellow:",
                    probe[
                        "yellow_rows"
                    ],
                    "red:",
                    probe[
                        "red_rows"
                    ],
                )

                print(
                    "   SH:",
                    probe["stats"]["SH"],
                    "CK:",
                    probe["stats"]["CK"],
                    "FK:",
                    probe["stats"]["FK"],
                )

                print(
                    "   STRUCTURE_OK:",
                    probe[
                        "structure_ok"
                    ],
                )

                print()

            except Exception as exc:
                error_count += 1

                results.append(False)

                print(
                    f"[{number}/"
                    f"{len(sample)}] "
                    f"{link.external_match_id} "
                    "ERROR:",
                    repr(exc),
                )

                print()

            if (
                source == "HTTP"
                and opts["sleep"] > 0
                and number < len(sample)
            ):
                time.sleep(
                    opts["sleep"]
                )

        run.request_count = (
            request_count
        )

        run.success_count = (
            success_count
        )

        run.error_count = (
            error_count
        )

        run.finished_at = (
            timezone.now()
        )

        if error_count == 0:
            run.status = "success"
        elif success_count:
            run.status = "partial"
        else:
            run.status = "failed"

        run.metadata = {
            **(
                run.metadata
                or {}
            ),
            "structure_ok_count": (
                sum(results)
            ),
            "sample_size": (
                len(results)
            ),
        }

        run.save()

        print("=" * 120)
        print("SUMMARY")
        print("=" * 120)

        print(
            "HTTP requests:",
            request_count,
        )

        print(
            "successful pages:",
            success_count,
        )

        print(
            "errors:",
            error_count,
        )

        print(
            "STRUCTURE_OK:",
            f"{sum(results)}/"
            f"{len(results)}",
        )

        print(
            "PROBE_OK:",
            (
                len(results) == 5
                and all(results)
            ),
        )
