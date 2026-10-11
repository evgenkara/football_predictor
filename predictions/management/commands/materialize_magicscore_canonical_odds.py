from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.models import (
    CanonicalOddsQuote,
)

from predictions.services.odds_foundation.canonical_ledger import (
    materialize_api_football,
    materialize_beton,
)


STATE_PATH = Path(
    "artifacts/odds_foundation_v1/"
    "canonical_materialization_state.json"
)


def _load_state() -> dict:
    if not STATE_PATH.exists():
        return {}

    return json.loads(
        STATE_PATH.read_text(
            encoding="utf-8"
        )
    )


def _save_state(
    state: dict,
) -> None:
    STATE_PATH.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    tmp = Path(
        str(STATE_PATH) + ".tmp"
    )

    tmp.write_text(
        json.dumps(
            state,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    os.replace(
        tmp,
        STATE_PATH,
    )


def _bootstrap_api_pk():
    """
    Existing ledger was historically materialized in
    ascending raw-snapshot PK order.

    Therefore max canonical source PK is a safe bootstrap
    high-watermark even though some earlier snapshots may
    have legitimately yielded zero Predictor-Core rows.
    """
    maximum = None

    keys = (
        CanonicalOddsQuote.objects
        .filter(
            provider="api_football",
            source_snapshot_key__startswith=
                "api_football:",
        )
        .values_list(
            "source_snapshot_key",
            flat=True,
        )
        .distinct()
    )

    for key in keys.iterator(
        chunk_size=10000
    ):
        try:
            pk = int(
                str(key).split(
                    ":",
                    1,
                )[1]
            )
        except Exception:
            continue

        if (
            maximum is None
            or pk > maximum
        ):
            maximum = pk

    return maximum


def _bootstrap_beton_watermark():
    """
    Bootstrap from latest canonical BETON observation.

    We deliberately use metadata_path="" so a snapshot
    with the exact same captured_at is still eligible once
    on the first incremental run. After that the exact
    scanned metadata path is persisted.
    """
    row = (
        CanonicalOddsQuote.objects
        .filter(
            provider="beton_altenar"
        )
        .order_by(
            "-captured_at"
        )
        .values(
            "captured_at",
        )
        .first()
    )

    if (
        not row
        or row["captured_at"] is None
    ):
        return None, None

    return (
        row["captured_at"],
        "",
    )


class Command(BaseCommand):
    help = (
        "Materialize API-Football/BETON normalized odds "
        "into the unified CanonicalOddsQuote ledger."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--provider",
            choices=(
                "api_football",
                "beton",
                "all",
            ),
            default="all",
        )

        parser.add_argument(
            "--beton-history-root",
            default=(
                "cache/beton_altenar/"
                "history"
            ),
        )

        parser.add_argument(
            "--limit",
            type=int,
            default=None,
        )

        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

        parser.add_argument(
            "--incremental",
            action="store_true",
            help=(
                "Process only raw snapshots after the "
                "persisted canonical materialization "
                "watermark."
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        provider = options[
            "provider"
        ]

        dry_run = options[
            "dry_run"
        ]

        incremental = options[
            "incremental"
        ]

        state = (
            _load_state()
            if incremental
            else {}
        )

        results = []

        try:
            if provider in (
                "api_football",
                "all",
            ):
                after_pk = None

                if incremental:
                    api_state = state.get(
                        "api_football",
                        {},
                    )

                    after_pk = (
                        api_state.get(
                            "last_scanned_snapshot_pk"
                        )
                    )

                    if after_pk is None:
                        after_pk = (
                            _bootstrap_api_pk()
                        )

                result = (
                    materialize_api_football(
                        dry_run=dry_run,
                        limit=options[
                            "limit"
                        ],
                        after_pk=after_pk,
                    )
                )

                result[
                    "incremental_after_pk"
                ] = after_pk

                results.append(
                    result
                )

                if (
                    incremental
                    and not dry_run
                    and result[
                        "last_snapshot_pk"
                    ] is not None
                ):
                    state[
                        "api_football"
                    ] = {
                        "last_scanned_snapshot_pk":
                            int(
                                result[
                                    "last_snapshot_pk"
                                ]
                            )
                    }

                    _save_state(
                        state
                    )

            if provider in (
                "beton",
                "all",
            ):
                after_captured_at = None
                after_metadata_path = None

                if incremental:
                    beton_state = (
                        state.get(
                            "beton_altenar",
                            {},
                        )
                    )

                    captured = (
                        beton_state.get(
                            "last_scanned_captured_at"
                        )
                    )

                    metadata_path = (
                        beton_state.get(
                            "last_scanned_metadata_path"
                        )
                    )

                    if captured:
                        after_captured_at = (
                            datetime.fromisoformat(
                                captured
                            )
                        )
                        after_metadata_path = (
                            metadata_path
                            or ""
                        )
                    else:
                        (
                            after_captured_at,
                            after_metadata_path,
                        ) = (
                            _bootstrap_beton_watermark()
                        )

                result = materialize_beton(
                    history_root=options[
                        "beton_history_root"
                    ],
                    dry_run=dry_run,
                    limit=options[
                        "limit"
                    ],
                    after_captured_at=
                        after_captured_at,
                    after_metadata_path=
                        after_metadata_path,
                )

                result[
                    "incremental_after_captured_at"
                ] = (
                    after_captured_at.isoformat()
                    if after_captured_at
                    is not None
                    else None
                )

                result[
                    "incremental_after_metadata_path"
                ] = after_metadata_path

                results.append(
                    result
                )

                last_captured = result[
                    "last_snapshot_captured_at"
                ]

                if (
                    incremental
                    and not dry_run
                    and last_captured
                ):
                    state[
                        "beton_altenar"
                    ] = {
                        "last_scanned_captured_at":
                            last_captured,

                        "last_scanned_metadata_path":
                            result[
                                "last_snapshot_metadata_path"
                            ],
                    }

                    _save_state(
                        state
                    )

        except Exception as exc:
            raise CommandError(
                str(exc)
            ) from exc

        self.stdout.write(
            "MAGICSCORE CANONICAL ODDS LEDGER v2"
        )

        self.stdout.write(
            f"dry_run: {dry_run}"
        )

        self.stdout.write(
            f"incremental: {incremental}"
        )

        if incremental:
            self.stdout.write(
                f"state: {STATE_PATH}"
            )

        for result in results:
            self.stdout.write("")

            for key, value in (
                result.items()
            ):
                self.stdout.write(
                    f"{key}: {value}"
                )
