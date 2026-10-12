"""Read-only Express v1.1 bot formatting, plus append-only notification delivery.

Never promotes research shadows, queries odds, or changes express research files.
"""
from __future__ import annotations

import fcntl
import json
import math
import os
from pathlib import Path

from predictions.services.model_arena import express_router_v11 as research

NOTIFICATION_STATE = research.ARTIFACTS / "telegram_notification_state.json"
NOTIFICATION_LOCK = research.ARTIFACTS / ".telegram_notification.lock"
MAX_EVENTS_PER_SEND = 6


def _read_jsonl(path: Path):
    if not path.is_file():
        return []
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def _load_state(path, digest):
    if not path.is_file():
        return {"schema_version": 1, "freeze_sha256": digest,
                "express_cursor": 0, "settlement_cursor": 0}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if (raw.get("schema_version") != 1 or raw.get("freeze_sha256") != digest
            or any(type(raw.get(key)) is not int or raw[key] < 0 for key in (
                "express_cursor", "settlement_cursor"))):
        raise RuntimeError("Express v1.1 Telegram state is invalid; manual review required")
    return raw


def _atomic_save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with tmp.open("x", encoding="utf-8") as out:
            json.dump(state, out, ensure_ascii=False, sort_keys=True, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _value(number, percent=False):
    if number is None:
        return "н/д"
    if not isinstance(number, (float, int)) or not math.isfinite(float(number)):
        return "н/д"
    return f"{number * 100:+.1f}%" if percent else f"{number:.2f}"


def format_report(payload: dict):
    """Concise read-only report from the official Express v1.1 report JSON."""
    if payload.get("experiment") != "express_router_v1_1":
        raise ValueError("Wrong Express report experiment")
    perf = payload["performance"]
    lines = [
        "🧩 MAGICSCORE EXPRESS v1.1",
        "🔬 PROSPECTIVE SHADOW · НЕ ДЛЯ ПУБЛИКАЦИИ",
        "",
        "Ноги: 1.30–1.50 · экспресс ≥2.00 · 2–3 события",
        f"Проверено ног: {payload['leg_evaluations']} · подходят: {payload['eligible_legs']}",
        f"Экспрессов: {payload['expresses']} · рассчитано: {payload['resolved']} · ожидают: {payload['pending']}",
        f"Независимых дней с результатами: {payload['distinct_kyiv_dates_with_resolutions']}",
        "",
        f"Победы: {perf['wins']}/{perf['n_finished']} · возвраты: {perf['n_refunded']}",
        f"Проходимость: {_value(perf['hit_rate_ex_refunds'], percent=True).replace('+', '')}",
        f"ROI (по рассчитанным): {_value(perf['roi_per_resolved_1u_stake'], percent=True)}",
        f"P/L (1 ед. на экспресс): {perf['total_profit_1u_stake']:+.2f} ед.",
    ]
    for strategy, title in (("PAIRWISE_2LEG", "2 ноги"), ("PAIRWISE_3LEG", "3 ноги")):
        row = payload["strategies"][strategy]
        lines.append(f"{title}: {row['n_resolved']} рассчитано, {row['wins']} побед, ROI {_value(row['roi_per_resolved_1u_stake'], percent=True)}")
    lines += [
        "",
        "Коэффициенты — исторические медианы T24, не котировки для ставки.",
        "Результаты одного дня зависимы; v1 и v1.1 — разные когорты.",
        "NO PRODUCT USE / NO AUTO PROMOTION",
    ]
    return "\n".join(lines)


def _event_key(row):
    value = row.get("express_id")
    if not isinstance(value, str) or not value or len(value) > 64:
        raise RuntimeError("Express event missing express_id")
    return value


def _validate_rows(expresses, settlements, digest):
    eids, sids = set(), set()
    for row in expresses:
        eid = _event_key(row)
        if row.get("freeze_sha256") != digest or eid in eids:
            raise RuntimeError("Express v1.1 Telegram source foreign/duplicate event")
        eids.add(eid)
    for row in settlements:
        eid = _event_key(row)
        if row.get("freeze_sha256") != digest or eid in sids or eid not in eids:
            raise RuntimeError("Express v1.1 Telegram source foreign/duplicate settlement")
        sids.add(eid)


def _render_event(kind, event):
    eid = _event_key(event)[:10]
    if kind == "express":
        legs = event["legs"]
        if len(legs) not in (2, 3) or event["leg_count"] != len(legs):
            raise RuntimeError("Invalid number of express legs")
        price = float(event["combined_odds"])
        if not math.isfinite(price) or price < 2:
            raise RuntimeError("Invalid express price")
        label = (f"🆕 {eid} · {len(legs)} ноги · ×{price:.2f} "
                 f"· {event['kyiv_date']}")
        details = ", ".join(
            f"#{int(leg['match_id'])} {leg['selected_outcome']} ×{float(leg['odds']):.2f}"
            for leg in legs
        )
        return label + "\n" + details
    if event.get("settlement_type") == "REFUNDED":
        icon, outcome = "↩️", "ВОЗВРАТ"
    elif event.get("hit") is True:
        icon, outcome = "✅", "ПРОШЁЛ"
    elif event.get("hit") is False:
        icon, outcome = "❌", "НЕ ПРОШЁЛ"
    else:
        raise RuntimeError("Invalid express settlement")
    return (f"{icon} {eid} · {outcome} · {event['kyiv_date']} "
            f"· результат {float(event['profit']):+.2f} ед.")


def deliver_updates(notifier, *, dry_run=False, baseline=False,
                    state_path=None, lock_path=None):
    """Send only unsent rows, one bounded batch per invocation.

    Cursor is persisted *after* acknowledged send; a crash between Telegram's
    delivery and the cursor write may retry a message. Exact-once external
    delivery cannot be guaranteed without a Telegram-side idempotency key.
    """
    if baseline and dry_run:
        raise ValueError("baseline and dry_run are mutually exclusive")
    _, digest = research.load_freeze()  # protects the frozen research contract
    path = state_path or NOTIFICATION_STATE
    lock = lock_path or NOTIFICATION_LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+") as guard:
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
        expresses = _read_jsonl(research.EXPRESSES)
        settlements = _read_jsonl(research.SETTLEMENTS)
        _validate_rows(expresses, settlements, digest)
        state = _load_state(path, digest)
        if (state["express_cursor"] > len(expresses) or
                state["settlement_cursor"] > len(settlements)):
            raise RuntimeError("Express v1.1 notification source shrank; do not reset state")
        if baseline:
            state["express_cursor"] = len(expresses)
            state["settlement_cursor"] = len(settlements)
            _atomic_save(path, state)
            return {"action": "baseline", "expresses": len(expresses),
                    "settlements": len(settlements)}
        pending_e = expresses[state["express_cursor"]:]
        pending_s = settlements[state["settlement_cursor"]:]
        # prioritize settled outcomes, but do not leave the new tickets out
        batch_s = pending_s[:3]
        batch_e = pending_e[:MAX_EVENTS_PER_SEND - len(batch_s)]
        messages = [_render_event("settled", x) for x in batch_s]
        messages += [_render_event("express", x) for x in batch_e]
        if not messages:
            return {"action": "quiet", "expresses": 0, "settlements": 0}
        header = "🧩 MAGICSCORE EXPRESS v1.1 — PROSPECTIVE SHADOW\n"
        body = "\n\n".join(messages)
        message = header + body + "\n\nT24 reference prices; not bookmaker quotes / not product picks."
        if len(message.encode("utf-16-le")) // 2 > 1900:
            raise RuntimeError("Telegram event batch too long; refuse partial delivery")
        if dry_run:
            return {"action": "dry_run", "expresses": len(batch_e),
                    "settlements": len(batch_s), "preview": message}
        if not notifier.enabled or not getattr(notifier, "allowed_user_ids", None):
            raise RuntimeError("Telegram admin notifier not configured")
        if not notifier.send(message):
            raise RuntimeError("Telegram delivery failed; state unchanged for retry")
        state["express_cursor"] += len(batch_e)
        state["settlement_cursor"] += len(batch_s)
        _atomic_save(path, state)
        return {"action": "sent", "expresses": len(batch_e),
                "settlements": len(batch_s)}
