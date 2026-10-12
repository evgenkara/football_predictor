from __future__ import annotations

import gzip
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from provider_data.models import (
    Provider,
    ProviderFetchRun,
    ProviderMatchLink,
    ProviderRawSnapshot,
)


PROVIDER_SLUG = "jleague_official"

BASE_URL = (
    "https://data.j-league.or.jp/SFMS02/"
)

DEFAULT_MANIFEST = (
    "artifacts/provider_forensics/"
    "jleague_sfms02_backfill_manifest_v1.json"
)

COLLECTOR_VERSION = (
    "jleague_sfms02_backfill_v1"
)

SCHEMA_VERSION = (
    "jleague_sfms02_html_v1"
)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 "
    "Chrome/140 Safari/537.36"
)


def safe_headers(headers):
    result = {}

    for key in (
        "Content-Type",
        "Content-Length",
        "Last-Modified",
        "ETag",
    ):
        value = headers.get(key)

        if value is not None:
            result[key] = value

    return result


def detail_semantics(raw: bytes):
    if not raw:
        return (
            "empty",
            False,
            "zero_bytes",
        )

    text = raw.decode(
        "utf-8",
        errors="replace",
    )

    # Structural signals already proven by the
    # SFMS02 forensic parser.
    signals = {
        "html": (
            "<html" in text.lower()
            or "<!doctype" in text.lower()
        ),
        "starter": "先発" in text,
        "bench": "控え" in text,
        "substitution": "交代" in text,
        "shots": "SH" in text,
        "corners": "CK" in text,
        "free_kicks": "FK" in text,
    }

    strong = (
        signals["html"]
        and signals["starter"]
        and signals["bench"]
    )

    if strong:
        return (
            "success",
            True,
            signals,
        )

    if len(raw) >= 5000:
        return (
            "partial",
            False,
            signals,
        )

    return (
        "empty",
        False,
        signals,
    )


def store_raw_html(
    *,
    raw: bytes,
    year: int,
    card_id: str,
):
    digest = hashlib.sha256(
        raw
    ).hexdigest()

    raw_root = Path(
        getattr(
            settings,
            "PROVIDER_RAW_ROOT",
            "/data/magicscore/provider_raw",
        )
    )

    rel = Path(
        "jleague_official"
    ) / str(year) / "detail" / card_id / (
        f"{digest}.html.gz"
    )

    target = raw_root / rel

    target.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    if target.exists():
        with gzip.open(
            target,
            "rb",
        ) as f:
            existing = f.read()

        existing_digest = (
            hashlib.sha256(
                existing
            ).hexdigest()
        )

        if existing_digest != digest:
            raise RuntimeError(
                "content-addressed storage "
                f"hash mismatch: {target}"
            )

        return (
            rel.as_posix(),
            digest,
        )

    fd, temp_name = (
        tempfile.mkstemp(
            prefix=".tmp-sfms02-",
            dir=target.parent,
        )
    )

    try:
        with os.fdopen(
            fd,
            "wb",
        ) as fileobj:

            with gzip.GzipFile(
                filename="",
                mode="wb",
                fileobj=fileobj,
                mtime=0,
            ) as gz:
                gz.write(raw)

            fileobj.flush()
            os.fsync(
                fileobj.fileno()
            )

        os.replace(
            temp_name,
            target,
        )

    finally:
        if os.path.exists(
            temp_name
        ):
            os.unlink(
                temp_name
            )

    return (
        rel.as_posix(),
        digest,
    )


class Command(BaseCommand):
    help = (
        "Resumable historical SFMS02 backfill "
        "for the frozen J2/J3 manifest."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--manifest",
            default=DEFAULT_MANIFEST,
        )

        parser.add_argument(
            "--limit",
            type=int,
            default=5,
        )

        parser.add_argument(
            "--sleep",
            type=float,
            default=1.5,
        )

        parser.add_argument(
            "--timeout",
            type=float,
            default=20.0,
        )

        parser.add_argument(
            "--league",
            choices=[
                "j2",
                "j3",
            ],
        )

        parser.add_argument(
            "--year",
            type=int,
            choices=[
                2023,
                2024,
                2025,
            ],
        )

        parser.add_argument(
            "--apply",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        manifest_path = Path(
            options["manifest"]
        )

        if not manifest_path.is_absolute():
            manifest_path = (
                Path(settings.BASE_DIR)
                / manifest_path
            )

        if not manifest_path.exists():
            raise CommandError(
                f"Manifest missing: "
                f"{manifest_path}"
            )

        payload = json.loads(
            manifest_path.read_text(
                encoding="utf-8"
            )
        )

        rows = list(
            payload.get(
                "rows",
                []
            )
        )

        if (
            payload.get(
                "foundation_total"
            )
            != 2362
        ):
            raise CommandError(
                "Unexpected foundation_total"
            )

        if (
            payload.get(
                "http_gets_needed"
            )
            != len(rows)
        ):
            raise CommandError(
                "Manifest count mismatch"
            )

        provider = (
            Provider.objects.get(
                slug=PROVIDER_SLUG
            )
        )

        admission_state = (
            provider.metadata or {}
        ).get(
            "admission_state"
        )

        self.stdout.write(
            "=" * 120
        )
        self.stdout.write(
            "J.LEAGUE SFMS02 "
            "RESUMABLE BACKFILL"
        )
        self.stdout.write(
            "=" * 120
        )

        self.stdout.write(
            f"manifest rows: "
            f"{len(rows)}"
        )

        self.stdout.write(
            f"admission_state: "
            f"{admission_state}"
        )

        league_filter = (
            options["league"]
        )

        year_filter = (
            options["year"]
        )

        selected = []

        for row in rows:
            tournament_id = int(
                row["tournament_id"]
            )

            league = (
                "j2"
                if tournament_id == 96
                else "j3"
            )

            year = int(
                row["kickoff"][:4]
            )

            if (
                league_filter
                and league
                != league_filter
            ):
                continue

            if (
                year_filter
                and year
                != year_filter
            ):
                continue

            selected.append(
                row
            )

        # Historical backfill is always newest -> oldest.
        selected.sort(
            key=lambda row: row["kickoff"],
            reverse=True,
        )

        existing_success = set(
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                semantic_status="success",
                external_match_id__in=[
                    row[
                        "external_match_id"
                    ]
                    for row in selected
                ],
                request_key__startswith=(
                    "data_detail:"
                ),
            )
            .values_list(
                "external_match_id",
                flat=True,
            )
        )

        pending = [
            row
            for row in selected
            if row[
                "external_match_id"
            ]
            not in existing_success
        ]

        self.stdout.write(
            f"selected: "
            f"{len(selected)}"
        )

        self.stdout.write(
            f"already successful: "
            f"{len(existing_success)}"
        )

        self.stdout.write(
            f"pending: "
            f"{len(pending)}"
        )

        limit = options["limit"]

        if limit is not None:
            pending = pending[
                :max(
                    0,
                    limit,
                )
            ]

        self.stdout.write(
            f"this run: "
            f"{len(pending)}"
        )

        if not options["apply"]:
            self.stdout.write("")
            self.stdout.write(
                "READ ONLY — no HTTP requests"
            )

            for row in pending[:20]:
                self.stdout.write(
                    "  "
                    f"{row['external_match_id']} "
                    f"{row['home']} - "
                    f"{row['away']}"
                )

            return

        if not pending:
            self.stdout.write(
                "Nothing to fetch."
            )
            return

        # Important:
        # p0_forensic permits only a tiny
        # validation run here.
        if (
            admission_state
            == "p0_forensic"
            and len(pending) > 5
        ):
            raise CommandError(
                "Provider is still "
                "admission_state=p0_forensic. "
                "Maximum allowed validation "
                "run is 5 requests."
            )

        scope_key = (
            "jleague_sfms02_backfill:"
            f"{league_filter or 'all'}:"
            f"{year_filter or 'all'}"
        )

        run = (
            ProviderFetchRun.objects
            .create(
                provider=provider,
                capability=(
                    "team_match_stats"
                ),
                scope_key=scope_key,
                scope={
                    "manifest": (
                        str(
                            manifest_path
                        )
                    ),
                    "selected": (
                        len(selected)
                    ),
                    "planned_requests": (
                        len(pending)
                    ),
                    "league": (
                        league_filter
                    ),
                    "year": (
                        year_filter
                    ),
                },
                status="running",
                metadata={
                    "collector_version": (
                        COLLECTOR_VERSION
                    ),
                    "resume_mode": True,
                },
            )
        )

        request_count = 0
        success_count = 0
        empty_count = 0
        error_count = 0

        sleep_seconds = float(
            options["sleep"]
        )

        timeout = float(
            options["timeout"]
        )

        try:
            for index, row in enumerate(
                pending,
                start=1,
            ):
                external_id = row[
                    "external_match_id"
                ]

                card_id = str(
                    row[
                        "match_card_id"
                    ]
                )

                year = int(
                    row["kickoff"][:4]
                )

                # Manifest integrity:
                # canonical link must still exist.
                link = (
                    ProviderMatchLink.objects
                    .filter(
                        provider=provider,
                        external_match_id=(
                            external_id
                        ),
                        is_safe=True,
                        match_id=row[
                            "canonical_match_id"
                        ],
                    )
                    .first()
                )

                if link is None:
                    raise CommandError(
                        "Foundation link mismatch: "
                        f"{external_id}"
                    )

                # Resume-safe recheck immediately
                # before every request.
                if (
                    ProviderRawSnapshot.objects
                    .filter(
                        provider=provider,
                        semantic_status="success",
                        external_match_id=(
                            external_id
                        ),
                        request_key=(
                            f"data_detail:"
                            f"{card_id}"
                        ),
                    )
                    .exists()
                ):
                    self.stdout.write(
                        f"[{index:04d}/"
                        f"{len(pending):04d}] "
                        f"SKIP {external_id}"
                    )
                    continue

                query = urlencode({
                    "match_card_id": (
                        card_id
                    ),
                })

                url = (
                    f"{BASE_URL}?"
                    f"{query}"
                )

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
                            "ja,en-US;q=0.8,"
                            "en;q=0.6"
                        ),
                    },
                    method="GET",
                )

                request_count += 1

                http_status = None
                raw = b""
                headers = {}
                error_text = ""

                try:
                    with urlopen(
                        request,
                        timeout=timeout,
                    ) as response:
                        http_status = (
                            response.status
                        )

                        headers = safe_headers(
                            response.headers
                        )

                        raw = (
                            response.read()
                        )

                except HTTPError as exc:
                    http_status = exc.code

                    headers = safe_headers(
                        exc.headers
                    )

                    try:
                        raw = exc.read()
                    except Exception:
                        raw = b""

                    error_text = (
                        f"HTTPError: "
                        f"{exc.code} "
                        f"{exc.reason}"
                    )

                except URLError as exc:
                    error_text = (
                        f"URLError: "
                        f"{exc.reason}"
                    )

                except Exception as exc:
                    error_text = (
                        f"{type(exc).__name__}: "
                        f"{exc}"
                    )

                if (
                    http_status == 200
                    and raw
                ):
                    (
                        semantic_status,
                        structurally_valid,
                        structural_signals,
                    ) = detail_semantics(
                        raw
                    )

                    (
                        payload_ref,
                        digest,
                    ) = store_raw_html(
                        raw=raw,
                        year=year,
                        card_id=card_id,
                    )

                else:
                    structurally_valid = False
                    structural_signals = {}

                    digest = (
                        hashlib.sha256(
                            raw
                        ).hexdigest()
                        if raw
                        else ""
                    )

                    payload_ref = ""

                    if http_status == 403:
                        semantic_status = (
                            "forbidden"
                        )

                    elif http_status == 429:
                        semantic_status = (
                            "rate_limited"
                        )

                    elif (
                        http_status == 200
                        and not raw
                    ):
                        semantic_status = (
                            "empty"
                        )

                    else:
                        semantic_status = (
                            "error"
                        )

                snapshot = (
                    ProviderRawSnapshot.objects
                    .create(
                        provider=provider,
                        fetch_run=run,
                        capability=(
                            "team_match_stats"
                        ),
                        phase="postmatch",
                        endpoint=BASE_URL,
                        request_key=(
                            f"data_detail:"
                            f"{card_id}"
                        ),
                        request_params={
                            "match_card_id": (
                                card_id
                            ),
                        },
                        external_match_id=(
                            external_id
                        ),
                        external_team_id="",
                        external_tournament_id=(
                            link
                            .external_tournament_id
                            or ""
                        ),
                        external_player_id="",
                        source_event_time=(
                            link.source_kickoff
                        ),
                        http_status=(
                            http_status
                        ),
                        semantic_status=(
                            semantic_status
                        ),
                        payload={
                            "surface": (
                                "SFMS02"
                            ),
                            "canonical_match_id": (
                                link.match_id
                            ),
                            "match_card_id": (
                                card_id
                            ),
                            "structurally_valid": (
                                structurally_valid
                            ),
                            "structural_signals": (
                                structural_signals
                            ),
                            "error": (
                                error_text
                            ),
                        },
                        payload_ref=(
                            payload_ref
                        ),
                        payload_size_bytes=(
                            len(raw)
                            if raw
                            else None
                        ),
                        content_sha256=(
                            digest
                        ),
                        response_headers=(
                            headers
                        ),
                        collector_version=(
                            COLLECTOR_VERSION
                        ),
                        schema_version=(
                            SCHEMA_VERSION
                        ),
                        metadata={
                            "historical": True,
                            "source": (
                                "official_data_site"
                            ),
                            "surface": (
                                "SFMS02"
                            ),
                            "manifest": (
                                manifest_path.name
                            ),
                        },
                    )
                )

                if (
                    semantic_status
                    == "success"
                ):
                    success_count += 1

                elif (
                    semantic_status
                    == "empty"
                ):
                    empty_count += 1

                else:
                    error_count += 1

                run.request_count = (
                    request_count
                )
                run.success_count = (
                    success_count
                )
                run.empty_count = (
                    empty_count
                )
                run.error_count = (
                    error_count
                )

                run.metadata = {
                    **(
                        run.metadata
                        or {}
                    ),
                    "last_external_match_id": (
                        external_id
                    ),
                    "last_snapshot_id": (
                        snapshot.id
                    ),
                    "last_index": index,
                }

                run.save(
                    update_fields=[
                        "request_count",
                        "success_count",
                        "empty_count",
                        "error_count",
                        "metadata",
                    ]
                )

                self.stdout.write(
                    f"[{index:04d}/"
                    f"{len(pending):04d}] "
                    f"{external_id} "
                    f"HTTP={http_status} "
                    f"status="
                    f"{semantic_status} "
                    f"bytes="
                    f"{len(raw)} "
                    f"snapshot="
                    f"{snapshot.id}"
                )

                # Stop quickly on provider blocking.
                if semantic_status in {
                    "forbidden",
                    "rate_limited",
                }:
                    raise CommandError(
                        "Provider returned "
                        f"{semantic_status}; "
                        "stopping immediately."
                    )

                if (
                    index
                    < len(pending)
                    and sleep_seconds > 0
                ):
                    time.sleep(
                        sleep_seconds
                    )

        except Exception as exc:
            run.status = (
                "partial"
                if request_count
                else "failed"
            )

            run.finished_at = (
                timezone.now()
            )

            run.request_count = (
                request_count
            )
            run.success_count = (
                success_count
            )
            run.empty_count = (
                empty_count
            )
            run.error_count = (
                error_count
            )
            run.error = (
                f"{type(exc).__name__}: "
                f"{exc}"
            )[:4000]

            run.save(
                update_fields=[
                    "status",
                    "finished_at",
                    "request_count",
                    "success_count",
                    "empty_count",
                    "error_count",
                    "error",
                ]
            )

            raise

        run.status = (
            "success"
            if error_count == 0
            else "partial"
        )

        run.finished_at = (
            timezone.now()
        )

        run.request_count = (
            request_count
        )
        run.success_count = (
            success_count
        )
        run.empty_count = (
            empty_count
        )
        run.error_count = (
            error_count
        )

        run.save(
            update_fields=[
                "status",
                "finished_at",
                "request_count",
                "success_count",
                "empty_count",
                "error_count",
            ]
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 120
        )
        self.stdout.write(
            "BACKFILL RUN COMPLETE"
        )
        self.stdout.write(
            "=" * 120
        )

        self.stdout.write(
            f"run_id: {run.id}"
        )

        self.stdout.write(
            f"requests: "
            f"{request_count}"
        )

        self.stdout.write(
            f"success: "
            f"{success_count}"
        )

        self.stdout.write(
            f"empty: "
            f"{empty_count}"
        )

        self.stdout.write(
            f"errors: "
            f"{error_count}"
        )

        snapshot_ids = list(
            ProviderRawSnapshot.objects
            .filter(
                fetch_run=run
            )
            .order_by("id")
            .values_list(
                "id",
                flat=True,
            )
        )

        self.stdout.write(
            "snapshot_ids: "
            + ",".join(
                str(x)
                for x in snapshot_ids
            )
        )
