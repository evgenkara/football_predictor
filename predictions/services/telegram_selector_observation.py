from __future__ import annotations

import fcntl
import hashlib
import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(
    "artifacts/product/"
    "telegram_selector_observation_v1"
)

SCHEMA_VERSION = (
    "telegram_selector_observation_v1"
)

VALID_STAGES = {
    "QUALIFIED",
    "SELECTED",
    "SEND_ATTEMPTED",
    "SEND_FAILED",
    "SENT",
    "SETTLED",
}

PRODUCT_BASE_COMMIT = "5d32ef4"

MIN_CONFIDENCE = 0.60
MIN_ODDS = 1.40


def _path(name):
    return Path(ROOT) / name


def _utc_now():
    return datetime.now(timezone.utc)


def _iso(value):
    if value is None:
        return None

    if isinstance(value, str):
        return value

    return value.isoformat()


def _canonical_bytes(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _sha(value):
    return hashlib.sha256(
        _canonical_bytes(value)
    ).hexdigest()


def _atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    tmp = path.with_suffix(
        path.suffix + ".tmp"
    )

    tmp.write_text(
        json.dumps(
            value,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    os.replace(tmp, path)


def freeze_observation(
    *,
    source_commit,
    product_base_commit,
):
    freeze_path = _path("freeze.json")

    if freeze_path.exists():
        freeze = load_freeze()

        if (
            freeze["source_commit"]
            != source_commit
        ):
            raise RuntimeError(
                "Observation freeze already exists "
                "for another source commit"
            )

        if (
            freeze["product_base_commit"]
            != product_base_commit
        ):
            raise RuntimeError(
                "Observation freeze product base "
                "does not match"
            )

        return freeze

    freeze = {
        "schema_version": SCHEMA_VERSION,
        "scientific_status": (
            "PROSPECTIVE_OBSERVATION_ONLY"
        ),
        "frozen_at": _iso(_utc_now()),
        "source_commit": source_commit,
        "product_base_commit": (
            product_base_commit
        ),
        "product_contract": {
            "market": "1X2",
            "model_version": (
                "magicscore_1x2_v0.9.1"
            ),
            "snapshot_label": "PROSPECTIVE",
            "minimum_confidence": (
                MIN_CONFIDENCE
            ),
            "minimum_odds": MIN_ODDS,
            "selection_policy_changed": False,
        },
        "stages": [
            "QUALIFIED",
            "SELECTED",
            "SEND_ATTEMPTED",
            "SEND_FAILED",
            "SENT",
            "SETTLED",
        ],
        "scientific_guard": {
            "no_threshold_selection": True,
            "no_product_routing": True,
            "no_auto_promotion": True,
            "pre_outcome_events_required": True,
            "research_after_send_forbidden": (
                "from selector fitting"
            ),
        },
    }

    freeze["sha256"] = _sha(freeze)

    _atomic_json(
        freeze_path,
        freeze,
    )

    return freeze


def load_freeze():
    path = _path("freeze.json")

    if not path.exists():
        raise FileNotFoundError(
            "Telegram selector observation "
            "freeze does not exist"
        )

    freeze = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    expected = freeze.get("sha256")

    unsigned = dict(freeze)
    unsigned.pop("sha256", None)

    actual = _sha(unsigned)

    if expected != actual:
        raise RuntimeError(
            "Observation freeze SHA mismatch"
        )

    if (
        freeze.get("schema_version")
        != SCHEMA_VERSION
    ):
        raise RuntimeError(
            "Observation freeze schema mismatch"
        )

    return freeze


def read_events():
    path = _path("events.jsonl")

    if not path.exists():
        return []

    rows = []

    with path.open(
        "r",
        encoding="utf-8",
    ) as fh:
        for lineno, raw in enumerate(
            fh,
            start=1,
        ):
            raw = raw.strip()

            if not raw:
                continue

            try:
                row = json.loads(raw)
            except Exception as exc:
                raise RuntimeError(
                    "Invalid observation JSONL "
                    f"at line {lineno}"
                ) from exc

            rows.append(row)

    return rows


def _event_key(
    *,
    stage,
    subscriber_id,
    snapshot_id,
):
    raw = (
        f"{SCHEMA_VERSION}|"
        f"{stage}|"
        f"{subscriber_id}|"
        f"{snapshot_id}"
    )

    return hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()


def append_event(event):
    #
    # Critical product safety property:
    #
    # If there is no frozen prospective contract,
    # observation is disabled.
    #
    try:
        freeze = load_freeze()
    except FileNotFoundError:
        return False

    stage = event.get("stage")

    if stage not in VALID_STAGES:
        raise ValueError(
            f"Invalid observation stage: {stage}"
        )

    subscriber_id = event.get(
        "subscriber_id"
    )
    snapshot_id = event.get(
        "snapshot_id"
    )

    if subscriber_id is None:
        raise ValueError(
            "subscriber_id is required"
        )

    if snapshot_id is None:
        raise ValueError(
            "snapshot_id is required"
        )

    row = dict(event)

    row.setdefault(
        "schema_version",
        SCHEMA_VERSION,
    )

    row.setdefault(
        "observed_at",
        _iso(_utc_now()),
    )

    row.setdefault(
        "freeze_sha256",
        freeze["sha256"],
    )

    row["event_key"] = _event_key(
        stage=stage,
        subscriber_id=subscriber_id,
        snapshot_id=snapshot_id,
    )

    root = Path(ROOT)
    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    lock_path = _path(".lock")
    events_path = _path("events.jsonl")

    with lock_path.open(
        "a+",
        encoding="utf-8",
    ) as lock:
        fcntl.flock(
            lock.fileno(),
            fcntl.LOCK_EX,
        )

        existing = {
            item.get("event_key")
            for item in read_events()
        }

        if row["event_key"] in existing:
            return False

        with events_path.open(
            "a",
            encoding="utf-8",
        ) as fh:
            fh.write(
                json.dumps(
                    row,
                    sort_keys=True,
                    ensure_ascii=False,
                )
                + "\n"
            )
            fh.flush()
            os.fsync(fh.fileno())

    return True


def _snapshot_fields(snapshot):
    return {
        "snapshot_id": snapshot.pk,
        "match_id": snapshot.match_id,
        "kickoff": _iso(
            snapshot.kickoff
        ),
        "generated_at": _iso(
            getattr(
                snapshot,
                "generated_at",
                None,
            )
        ),
        "model_version": getattr(
            snapshot,
            "model_version",
            None,
        ),
        "snapshot_label": getattr(
            snapshot,
            "snapshot_label",
            None,
        ),
        "predicted_outcome": getattr(
            snapshot,
            "predicted_outcome",
            None,
        ),
        "confidence": float(
            snapshot.confidence
        ),
        "high_confidence": bool(
            getattr(
                snapshot,
                "high_confidence",
                False,
            )
        ),
    }


def _market_fields(market):
    odds_snapshot = market.get(
        "odds_snapshot"
    )

    return {
        "odds": (
            float(market["odds"])
            if market.get("odds")
            is not None
            else None
        ),
        "odds_snapshot_id": (
            getattr(
                odds_snapshot,
                "pk",
                None,
            )
            if odds_snapshot
            is not None
            else None
        ),
        "odds_captured_at": (
            _iso(
                getattr(
                    odds_snapshot,
                    "captured_at",
                    None,
                )
            )
            if odds_snapshot
            is not None
            else None
        ),
        "odds_snapshot_label": (
            getattr(
                odds_snapshot,
                "snapshot_label",
                None,
            )
            if odds_snapshot
            is not None
            else None
        ),
    }


def observe_selection(
    *,
    subscriber,
    plan,
    eligible,
    selected,
    now,
    daily_limit,
    already_sent,
    remaining,
):
    if getattr(
        subscriber,
        "is_admin",
        False,
    ):
        return

    subscriber_id = subscriber.pk

    selected_ids = {
        snapshot.pk
        for snapshot, _ in selected
    }

    selected_rank = {
        snapshot.pk: index
        for index, (
            snapshot,
            _,
        ) in enumerate(
            selected,
            start=1,
        )
    }

    for eligible_order, (
        snapshot,
        market,
    ) in enumerate(
        eligible,
        start=1,
    ):
        base = {
            "stage": "QUALIFIED",
            "subscriber_id": (
                subscriber_id
            ),
            "plan": plan,
            "decision_at": _iso(now),
            "daily_limit": daily_limit,
            "already_sent_today": (
                already_sent
            ),
            "remaining_quota": remaining,
            "eligible_order": (
                eligible_order
            ),
            "selected": (
                snapshot.pk
                in selected_ids
            ),
            "selection_scope": (
                "UNLIMITED"
                if daily_limit is None
                else "TODAY_QUOTA"
            ),
            "outcome_access": (
                "PRE_OUTCOME"
            ),
        }

        base.update(
            _snapshot_fields(snapshot)
        )
        base.update(
            _market_fields(market)
        )

        append_event(base)

    for snapshot, market in selected:
        event = {
            "stage": "SELECTED",
            "subscriber_id": (
                subscriber_id
            ),
            "plan": plan,
            "decision_at": _iso(now),
            "daily_limit": daily_limit,
            "already_sent_today": (
                already_sent
            ),
            "remaining_quota": remaining,
            "selected_rank": (
                selected_rank[
                    snapshot.pk
                ]
            ),
            "outcome_access": (
                "PRE_OUTCOME"
            ),
        }

        event.update(
            _snapshot_fields(snapshot)
        )
        event.update(
            _market_fields(market)
        )

        append_event(event)


def observe_selection_safe(**kwargs):
    try:
        observe_selection(**kwargs)
    except Exception:
        #
        # Observation MUST NEVER break
        # Telegram product delivery.
        #
        return False

    return True


def _delivery_event(
    *,
    stage,
    delivery,
    plan=None,
    odds=None,
    observed_at=None,
    **extra,
):
    snapshot = delivery.snapshot

    event = {
        "stage": stage,
        "subscriber_id": (
            delivery.subscriber_id
        ),
        "delivery_id": delivery.pk,
        "plan": plan,
        "odds": (
            float(odds)
            if odds is not None
            else None
        ),
        "observed_at": (
            _iso(observed_at)
            if observed_at
            else _iso(_utc_now())
        ),
        "outcome_access": (
            "POST_OUTCOME"
            if stage == "SETTLED"
            else "PRE_OUTCOME"
        ),
    }

    event.update(
        _snapshot_fields(snapshot)
    )

    event.update(extra)

    return event


def observe_send_attempt_safe(
    *,
    deliveries,
    plan,
    odds_by_delivery,
):
    try:
        for delivery in deliveries:
            if delivery.subscriber.is_admin:
                continue

            append_event(
                _delivery_event(
                    stage="SEND_ATTEMPTED",
                    delivery=delivery,
                    plan=plan,
                    odds=odds_by_delivery.get(
                        delivery.pk
                    ),
                )
            )
    except Exception:
        return False

    return True


def observe_send_failed_safe(
    *,
    deliveries,
    plan,
    odds_by_delivery,
    failure_class,
):
    try:
        for delivery in deliveries:
            if delivery.subscriber.is_admin:
                continue

            append_event(
                _delivery_event(
                    stage="SEND_FAILED",
                    delivery=delivery,
                    plan=plan,
                    odds=odds_by_delivery.get(
                        delivery.pk
                    ),
                    failure_class=str(
                        failure_class
                    )[:120],
                )
            )
    except Exception:
        return False

    return True


def observe_sent_safe(
    *,
    delivery,
    plan,
    access,
    odds,
    sent_at,
    message_id,
):
    try:
        if delivery.subscriber.is_admin:
            return True

        append_event(
            _delivery_event(
                stage="SENT",
                delivery=delivery,
                plan=plan,
                odds=odds,
                observed_at=sent_at,
                access_at_send=access,
                prediction_message_id=(
                    message_id
                ),
                provenance=(
                    "LIVE_NOTIFIER"
                ),
            )
        )
    except Exception:
        return False

    return True


def reconcile_sent_from_db():
    freeze = load_freeze()

    from datetime import datetime

    from predictions.models import (
        MagicscoreTelegramDelivery,
    )

    frozen_at = datetime.fromisoformat(
        freeze["frozen_at"].replace(
            "Z",
            "+00:00",
        )
    )

    rows = (
        MagicscoreTelegramDelivery.objects
        .filter(
            prediction_sent_at__gte=(
                frozen_at
            ),
            subscriber__is_admin=False,
        )
        .exclude(
            subscriber_id=2
        )
        .select_related(
            "subscriber",
            "snapshot",
        )
        .order_by(
            "prediction_sent_at",
            "pk",
        )
    )

    added = 0

    for delivery in rows:
        event = _delivery_event(
            stage="SENT",
            delivery=delivery,
            plan=delivery.plan_at_send,
            odds=(
                delivery
                .predicted_outcome_odds_at_send
            ),
            observed_at=(
                delivery.prediction_sent_at
            ),
            access_at_send=(
                delivery.access_at_send
            ),
            prediction_message_id=(
                delivery.prediction_message_id
            ),
            provenance=(
                "DELIVERY_DB_RECONCILE"
            ),
        )

        if append_event(event):
            added += 1

    return {
        "delivery_rows": rows.count(),
        "new_sent_events": added,
    }


def settle_from_db():
    from predictions.models import (
        MagicscorePredictionSnapshot,
    )

    events = read_events()

    sent_pairs = {
        (
            row["subscriber_id"],
            row["snapshot_id"],
        )
        for row in events
        if row.get("stage") == "SENT"
    }

    snapshot_ids = {
        snapshot_id
        for _, snapshot_id
        in sent_pairs
    }

    snapshots = {
        row.pk: row
        for row in (
            MagicscorePredictionSnapshot
            .objects
            .filter(
                pk__in=snapshot_ids
            )
        )
    }

    added = 0
    pending = 0

    for subscriber_id, snapshot_id in sorted(
        sent_pairs
    ):
        snapshot = snapshots.get(
            snapshot_id
        )

        if snapshot is None:
            continue

        status = getattr(
            snapshot,
            "settlement_status",
            None,
        )

        if status == "PENDING":
            pending += 1
            continue

        event = {
            "stage": "SETTLED",
            "subscriber_id": (
                subscriber_id
            ),
            "snapshot_id": snapshot.pk,
            "match_id": snapshot.match_id,
            "kickoff": _iso(
                snapshot.kickoff
            ),
            "model_version": (
                snapshot.model_version
            ),
            "snapshot_label": (
                snapshot.snapshot_label
            ),
            "predicted_outcome": (
                snapshot.predicted_outcome
            ),
            "confidence": float(
                snapshot.confidence
            ),
            "settlement_status": status,
            "correct": getattr(
                snapshot,
                "correct",
                None,
            ),
            "outcome_access": (
                "POST_OUTCOME"
            ),
        }

        if append_event(event):
            added += 1

    return {
        "sent_pairs": len(sent_pairs),
        "new_settlements": added,
        "pending": pending,
    }


def checked_events():
    freeze = load_freeze()
    events = read_events()

    keys = [
        row.get("event_key")
        for row in events
    ]

    if len(keys) != len(set(keys)):
        raise RuntimeError(
            "Duplicate observation event_key"
        )

    for row in events:
        if (
            row.get("schema_version")
            != SCHEMA_VERSION
        ):
            raise RuntimeError(
                "Observation event schema "
                "mismatch"
            )

        if (
            row.get("freeze_sha256")
            != freeze["sha256"]
        ):
            raise RuntimeError(
                "Observation event freeze "
                "mismatch"
            )

        if (
            row.get("stage")
            not in VALID_STAGES
        ):
            raise RuntimeError(
                "Unknown observation stage"
            )

    return events


def build_report():
    freeze = load_freeze()
    events = checked_events()

    counts = Counter(
        row["stage"]
        for row in events
    )

    def pairs(stage):
        return {
            (
                row["subscriber_id"],
                row["snapshot_id"],
            )
            for row in events
            if row["stage"] == stage
        }

    qualified = pairs("QUALIFIED")
    selected = pairs("SELECTED")
    attempted = pairs(
        "SEND_ATTEMPTED"
    )
    failed = pairs("SEND_FAILED")
    sent = pairs("SENT")
    settled = pairs("SETTLED")

    sent_snapshots = {
        snapshot_id
        for _, snapshot_id in sent
    }

    settled_rows = {}

    for row in events:
        if row["stage"] != "SETTLED":
            continue

        settled_rows.setdefault(
            row["snapshot_id"],
            row,
        )

    valid_results = [
        row
        for snapshot_id, row
        in settled_rows.items()
        if snapshot_id
        in sent_snapshots
        and isinstance(
            row.get("correct"),
            bool,
        )
    ]

    wins = sum(
        row["correct"]
        for row in valid_results
    )
    losses = len(valid_results) - wins

    accuracy = (
        wins / len(valid_results)
        if valid_results
        else None
    )

    def pct(num, den):
        if not den:
            return "n/a"

        return (
            f"{100.0 * num / den:.2f}%"
        )

    lines = [
        "=" * 96,
        (
            "MAGICSCORE TELEGRAM "
            "SELECTOR OBSERVATION LEDGER v1"
        ),
        "=" * 96,
        (
            "PROSPECTIVE OBSERVATION ONLY / "
            "NO PRODUCT ROUTING / "
            "NO THRESHOLD SELECTION"
        ),
        "",
        "FREEZE",
        (
            "frozen_at: "
            f"{freeze['frozen_at']}"
        ),
        (
            "source_commit: "
            f"{freeze['source_commit']}"
        ),
        (
            "product_base_commit: "
            f"{freeze['product_base_commit']}"
        ),
        (
            "SHA256: "
            f"{freeze['sha256']}"
        ),
        "",
        "EVENT COUNTS",
    ]

    for stage in (
        "QUALIFIED",
        "SELECTED",
        "SEND_ATTEMPTED",
        "SEND_FAILED",
        "SENT",
        "SETTLED",
    ):
        lines.append(
            f"{stage:<16} "
            f"{counts[stage]}"
        )

    lines.extend(
        [
            "",
            "FUNNEL — PER SUBSCRIBER×SNAPSHOT",
            (
                f"qualified:      "
                f"{len(qualified)}"
            ),
            (
                f"selected:       "
                f"{len(selected)} "
                f"({pct(len(selected), len(qualified))})"
            ),
            (
                f"send attempted: "
                f"{len(attempted)} "
                f"({pct(len(attempted), len(selected))})"
            ),
            (
                f"send failed:    "
                f"{len(failed)}"
            ),
            (
                f"sent:           "
                f"{len(sent)} "
                f"({pct(len(sent), len(attempted))})"
            ),
            (
                f"settled:        "
                f"{len(settled)}"
            ),
            "",
            "INTEGRITY",
            (
                "selected without qualified: "
                f"{len(selected - qualified)}"
            ),
            (
                "attempted without selected: "
                f"{len(attempted - selected)}"
            ),
            (
                "sent without selected: "
                f"{len(sent - selected)}"
            ),
            (
                "settled without sent: "
                f"{len(settled - sent)}"
            ),
            "",
            "UNIQUE SENT PREDICTION PERFORMANCE",
            (
                "unique sent snapshots: "
                f"{len(sent_snapshots)}"
            ),
            (
                "valid settled unique: "
                f"{len(valid_results)}"
            ),
            (
                f"W/L: {wins}/{losses}"
            ),
            (
                "accuracy: "
                + (
                    f"{accuracy:.2%}"
                    if accuracy
                    is not None
                    else "n/a"
                )
            ),
            "",
            "SCIENTIFIC GUARD",
            (
                "Observation records what the "
                "current product did."
            ),
            (
                "It does not select a new "
                "Telegram policy."
            ),
            (
                "Thresholds may not be optimized "
                "on future outcomes before a "
                "separate frozen selector contract."
            ),
        ]
    )

    return "\n".join(lines)
