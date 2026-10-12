from datetime import (
    date,
    datetime,
    time,
    timedelta,
)

from django.utils import timezone

from predictions.models import (
    MagicscorePredictionSnapshot,
    OfficialPick,
)


REPORT_AFTER_LOCAL_HOUR = 10

# Feature launch date. Prevents historical report spam.
REPORT_START_DATE = date(2026, 9, 17)


TIER_ORDER = (
    "high_confidence",
    "strong_signal",
    "solid_signal",
)


TIER_LABELS = {
    "high_confidence": "🔥 HIGH CONFIDENCE",
    "strong_signal": "⚡ STRONG SIGNAL",
    "solid_signal": "🟢 SOLID SIGNAL",
}


TEXTS = {
    "ru": {
        "title": "📊 MAGICSCORE — DAILY OFFICIAL PICKS",
        "total": "Всего Official Picks",
        "correct": "Верно",
        "wrong": "Неверно",
        "void": "Void",
        "accuracy": "Точность",
        "avg_odds": "Средний коэффициент",
        "profit": "Результат (1u)",
        "roi": "ROI",
        "all_note": (
            "Отчёт включает ВСЕ Official Picks системы, "
            "независимо от тарифа."
        ),
        "none": "В этот день Official Picks не было.",
    },

    "uk": {
        "title": "📊 MAGICSCORE — DAILY OFFICIAL PICKS",
        "total": "Усього Official Picks",
        "correct": "Правильно",
        "wrong": "Неправильно",
        "void": "Void",
        "accuracy": "Точність",
        "avg_odds": "Середній коефіцієнт",
        "profit": "Результат (1u)",
        "roi": "ROI",
        "all_note": (
            "Звіт включає ВСІ Official Picks системи, "
            "незалежно від тарифу."
        ),
        "none": "Цього дня Official Picks не було.",
    },

    "en": {
        "title": "📊 MAGICSCORE — DAILY OFFICIAL PICKS",
        "total": "Total Official Picks",
        "correct": "Correct",
        "wrong": "Wrong",
        "void": "Void",
        "accuracy": "Accuracy",
        "avg_odds": "Average odds",
        "profit": "Result (1u)",
        "roi": "ROI",
        "all_note": (
            "This report includes ALL system Official Picks, "
            "regardless of plan."
        ),
        "none": "There were no Official Picks on this day.",
    },
}


def due_report_date(now=None):
    now = now or timezone.now()
    local_now = timezone.localtime(now)

    if local_now.hour < REPORT_AFTER_LOCAL_HOUR:
        return None

    value = local_now.date() - timedelta(days=1)

    if value < REPORT_START_DATE:
        return None

    return value


def local_day_bounds(report_date):
    tz = timezone.get_current_timezone()

    start = timezone.make_aware(
        datetime.combine(
            report_date,
            time.min,
        ),
        tz,
    )

    end = timezone.make_aware(
        datetime.combine(
            report_date + timedelta(days=1),
            time.min,
        ),
        tz,
    )

    return start, end


def _tier(pick):
    tier = (
        (pick.metadata or {})
        .get("signal_tier")
    )

    if tier in TIER_ORDER:
        return tier

    snapshot = pick.prediction_snapshot

    if snapshot.high_confidence:
        return "high_confidence"

    if pick.model_probability >= 0.700:
        return "strong_signal"

    return "solid_signal"


def build_report(report_date):
    start, end = local_day_bounds(
        report_date
    )

    picks = list(
        OfficialPick.objects
        .filter(
            selection_version=(
                OfficialPick.SELECTION_VERSION_V2
            ),
            prediction_snapshot__kickoff__gte=start,
            prediction_snapshot__kickoff__lt=end,
        )
        .select_related(
            "prediction_snapshot",
            "match",
        )
        .order_by(
            "prediction_snapshot__kickoff",
            "id",
        )
    )

    pending = [
        pick
        for pick in picks
        if (
            pick.prediction_snapshot
            .settlement_status
            ==
            MagicscorePredictionSnapshot
            .SettlementStatus
            .PENDING
        )
    ]

    if pending:
        return {
            "ready": False,
            "report_date": report_date,
            "pending": len(pending),
            "total": len(picks),
        }

    settled = []
    void = []

    for pick in picks:
        snapshot = pick.prediction_snapshot

        if (
            snapshot.settlement_status
            ==
            MagicscorePredictionSnapshot
            .SettlementStatus
            .VOID
        ):
            void.append(pick)
        else:
            settled.append(pick)

    correct = [
        pick
        for pick in settled
        if (
            pick.prediction_snapshot
            .correct
            is True
        )
    ]

    wrong = [
        pick
        for pick in settled
        if (
            pick.prediction_snapshot
            .correct
            is False
        )
    ]

    settled_count = (
        len(correct)
        + len(wrong)
    )

    accuracy = (
        len(correct)
        / settled_count
        if settled_count
        else None
    )

    odds = [
        pick.bookmaker_odds
        for pick in settled
    ]

    avg_odds = (
        sum(odds) / len(odds)
        if odds
        else None
    )

    profit = 0.0

    for pick in settled:

        if (
            pick.prediction_snapshot
            .correct
            is True
        ):
            profit += (
                pick.bookmaker_odds
                - 1.0
            )
        else:
            profit -= 1.0

    roi = (
        profit / settled_count
        if settled_count
        else None
    )

    tiers = {}

    for tier in TIER_ORDER:

        group = [
            pick
            for pick in settled
            if _tier(pick) == tier
        ]

        group_correct = sum(
            1
            for pick in group
            if (
                pick.prediction_snapshot
                .correct
                is True
            )
        )

        tiers[tier] = {
            "total": len(group),
            "correct": group_correct,
            "accuracy": (
                group_correct / len(group)
                if group
                else None
            ),
        }

    return {
        "ready": True,

        "report_date": report_date,

        "total": len(picks),

        "settled": settled_count,

        "correct": len(correct),

        "wrong": len(wrong),

        "void": len(void),

        "accuracy": accuracy,

        "avg_odds": avg_odds,

        "profit": profit,

        "roi": roi,

        "tiers": tiers,
    }


def render_report(data, lang):
    lang = (
        lang
        if lang in TEXTS
        else "en"
    )

    text = TEXTS[lang]

    report_date = data[
        "report_date"
    ]

    lines = [
        text["title"],
        report_date.strftime("%d.%m.%Y"),
        "",
        (
            f"📌 {text['total']}: "
            f"{data['total']}"
        ),
    ]

    if data["total"] == 0:
        lines.extend([
            "",
            text["none"],
            "",
            "FREE 3 · PLUS 10 · PRO ALL",
        ])

        return "\n".join(lines)

    accuracy = (
        f"{data['accuracy']:.1%}"
        if data["accuracy"] is not None
        else "—"
    )

    avg_odds = (
        f"{data['avg_odds']:.2f}"
        if data["avg_odds"] is not None
        else "—"
    )

    roi = (
        f"{data['roi']:+.1%}"
        if data["roi"] is not None
        else "—"
    )

    lines.extend([
        f"✅ {text['correct']}: {data['correct']}",
        f"❌ {text['wrong']}: {data['wrong']}",
        f"➖ {text['void']}: {data['void']}",
        "",
        f"🎯 {text['accuracy']}: {accuracy}",
        f"📈 {text['avg_odds']}: {avg_odds}",
        (
            f"💰 {text['profit']}: "
            f"{data['profit']:+.2f}u"
        ),
        f"📊 {text['roi']}: {roi}",
        "",
    ])

    for tier in TIER_ORDER:

        item = data["tiers"][tier]

        accuracy = (
            f"{item['accuracy']:.1%}"
            if item["accuracy"] is not None
            else "—"
        )

        lines.append(
            f"{TIER_LABELS[tier]}: "
            f"{item['correct']}/"
            f"{item['total']} "
            f"({accuracy})"
        )

    lines.extend([
        "",
        "FREE 3 · PLUS 10 · PRO ALL",
        text["all_note"],
    ])

    return "\n".join(lines)
