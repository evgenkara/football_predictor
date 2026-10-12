"""Collect canonical milestones from durable Magicscore product records."""

from dataclasses import dataclass, field

from django.db.models import Count, Max, Q
from django.utils import timezone

from chronicle.models import ChronicleEntry
from predictions.models import MagicscoreExpressPick, MagicscorePredictionSnapshot
from predictions.services.magicscore_v091.constants import MODEL_VERSION
from predictions.services.telegram_analytics import customers
from predictions.services.express_shadow_reporting import STRATEGIES as EXPRESS_STRATEGIES, _pick_state

PREDICTION_THRESHOLDS = (100, 250, 500, 1000, 2500, 5000, 10000)
EXPRESS_THRESHOLDS = (25, 50, 100, 250, 500, 1000)
TELEGRAM_THRESHOLDS = PREDICTION_THRESHOLDS


@dataclass
class CollectorResult:
    created: list = field(default_factory=list)
    updated: list = field(default_factory=list)
    already_exists: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    would_create: list = field(default_factory=list)
    would_update: list = field(default_factory=list)


def _collector_owned(entry, defaults, identity_facts):
    """Require the collector's provenance and stable milestone facts before publishing."""
    return (
        all(getattr(entry, field) == defaults.get(field, "") for field in
            ("category", "source_type", "source_ref", "model_version"))
        and isinstance(entry.facts, dict)
        and all(entry.facts.get(key) == defaults["facts"][key] for key in identity_facts)
    )


def _record(section, event_key, defaults, dry_run, identity_facts):
    if dry_run:
        entry = ChronicleEntry.objects.filter(event_key=event_key).first()
        if entry is None:
            section.would_create.append(event_key)
        elif (entry.visibility == ChronicleEntry.Visibility.INTERNAL
              and _collector_owned(entry, defaults, identity_facts)):
            section.would_update.append(event_key)
        else:
            section.already_exists.append(event_key)
        return
    entry, created = ChronicleEntry.objects.get_or_create(event_key=event_key, defaults=defaults)
    if created:
        section.created.append(event_key)
    elif (entry.visibility == ChronicleEntry.Visibility.INTERNAL
          and _collector_owned(entry, defaults, identity_facts)
          and ChronicleEntry.objects.filter(pk=entry.pk, visibility=ChronicleEntry.Visibility.INTERNAL)
          .update(visibility=ChronicleEntry.Visibility.PUBLIC)):
        section.updated.append(event_key)
    else:
        section.already_exists.append(event_key)


def _prediction_events(section, dry_run, collected_at):
    # The report uses this model and settlement status for accuracy. Restrict to
    # its actual prospective records, excluding research/backtest snapshots.
    snapshots = MagicscorePredictionSnapshot.objects.filter(
        model_version=MODEL_VERSION, snapshot_label__iexact="PROSPECTIVE")
    settled = snapshots.filter(settlement_status=MagicscorePredictionSnapshot.SettlementStatus.SETTLED)
    aggregate = settled.aggregate(count=Count("pk"), wins=Count("pk", filter=Q(correct=True)),
                                  losses=Count("pk", filter=Q(correct=False)),
                                  latest=Max("settled_at"))
    count = aggregate["count"]
    void = snapshots.filter(settlement_status=MagicscorePredictionSnapshot.SettlementStatus.VOID).count()
    metrics = {"wins": aggregate["wins"], "losses": aggregate["losses"],
               "accuracy": 100.0 * aggregate["wins"] / count if count else None,
               "scope": "current_prospective_snapshot"}
    for threshold in PREDICTION_THRESHOLDS:
        key = f"prediction_settled_{threshold}"
        if count < threshold:
            section.skipped.append(key)
            continue
        # A precise crossing time is only defensible when all settled rows have it.
        crossing = None
        if not settled.filter(settled_at__isnull=True).exists():
            crossing = (settled.order_by("settled_at", "pk")
                        .values_list("settled_at", flat=True)[threshold - 1])
        _record(section, key, {
            "occurred_at": crossing or collected_at,
            "category": ChronicleEntry.Category.PREDICTIONS,
            "title": f"Magicscore reached {threshold} settled prospective predictions",
            "facts": {"settled_threshold": threshold, "actual_settled_at_collection": count,
                      "void_at_collection": void, "model_version": MODEL_VERSION,
                      "crossing_time_known": crossing is not None},
            "metrics": metrics, "model_version": MODEL_VERSION,
            "source_type": ChronicleEntry.SourceType.MODEL,
            "source_ref": "predictions.MagicscorePredictionSnapshot",
            "visibility": ChronicleEntry.Visibility.PUBLIC,
        }, dry_run, ("settled_threshold", "model_version"))


def _express_events(section, dry_run, collected_at):
    for experiment, version in EXPRESS_STRATEGIES:
        picks = (MagicscoreExpressPick.objects.filter(selection_version=version)
                 .prefetch_related("legs__prediction_snapshot"))
        rows = [(pick, _pick_state(pick)) for pick in picks]
        settled = [(pick, state) for pick, state in rows if state["status"] in ("WIN", "LOSS")]
        count = len(settled)
        wins = sum(state["status"] == "WIN" for _, state in settled)
        losses = count - wins
        void = sum(state["status"] == "VOID" for _, state in rows)
        profit = sum(state["profit"] for _, state in settled)
        metrics = {"hit_rate": 100.0 * wins / count if count else None,
                   "roi": 100.0 * profit / count if count else None,
                   "profit_units": profit,
                   "average_odds": sum(pick.combined_odds for pick, _ in settled) / count if count else None,
                   "scope": "current_experiment_snapshot"}
        crossing_time_known = all(
            all(leg.prediction_snapshot.settled_at is not None for leg in state["legs"])
            for _, state in settled)
        ordered = sorted(settled, key=lambda row: (row[1]["resolved_at"], row[0].pk))
        for threshold in EXPRESS_THRESHOLDS:
            key = f"express_{experiment.lower()}_settled_{threshold}"
            if count < threshold:
                section.skipped.append(key)
                continue
            _record(section, key, {
                "occurred_at": ordered[threshold - 1][1]["resolved_at"] if crossing_time_known else collected_at,
                "category": ChronicleEntry.Category.EXPERIMENT,
                "title": f"{experiment} reached {threshold} settled Express Shadow picks",
                "facts": {"experiment": experiment, "selection_version": version,
                          "settled_threshold": threshold, "current_settled": count,
                          "wins": wins, "losses": losses, "void": void,
                          "crossing_time_known": crossing_time_known},
                "metrics": metrics, "model_version": MODEL_VERSION,
                "source_type": ChronicleEntry.SourceType.REPORT,
                "source_ref": "report_magicscore_express_shadow",
                "visibility": ChronicleEntry.Visibility.PUBLIC,
            }, dry_run, ("experiment", "selection_version", "settled_threshold"))


def _telegram_events(section, dry_run, collected_at):
    # Match the customer-facing analytics report, including its legacy admin PK
    # exclusion as well as the explicit is_admin flag.
    qs = customers()
    count = qs.count()
    for threshold in TELEGRAM_THRESHOLDS:
        key = f"telegram_users_{threshold}"
        if count < threshold:
            section.skipped.append(key)
            continue
        crossing = qs.order_by("subscribed_at", "pk").values_list("subscribed_at", flat=True)[threshold - 1]
        _record(section, key, {
            "occurred_at": crossing or collected_at,
            "category": ChronicleEntry.Category.TELEGRAM,
            "title": f"Magicscore Telegram reached {threshold} customers",
            "facts": {"customer_threshold": threshold, "current_customers": count,
                      "count_scope": "all_registered_non_admin_customers"},
            "source_type": ChronicleEntry.SourceType.TELEGRAM,
            "source_ref": "predictions.services.telegram_analytics.customers",
            "visibility": ChronicleEntry.Visibility.PUBLIC,
        }, dry_run, ("customer_threshold", "count_scope"))


COLLECTORS = (
    ("prediction", _prediction_events),
    ("express", _express_events),
    ("telegram", _telegram_events),
)


def collect_chronicle_events(*, dry_run=False):
    """Run independent collectors; return event keys and explicit errors by section."""
    result = {}
    collected_at = timezone.now()
    for name, collector in COLLECTORS:
        section = result[name] = CollectorResult()
        try:
            collector(section, dry_run, collected_at)
        except Exception as exc:
            section.errors.append(f"{type(exc).__name__}: {exc}")
    return result


def record_release(*, event_key, title, version, facts=None, occurred_at=None):
    """Explicit, idempotent release record; returns (entry, created)."""
    if not event_key or not title or not version:
        raise ValueError("event_key, title, and version are required")
    return ChronicleEntry.objects.get_or_create(event_key=event_key, defaults={
        "occurred_at": occurred_at or timezone.now(),
        "category": ChronicleEntry.Category.RELEASE,
        "title": title,
        "facts": {**(facts or {}), "version": version},
        "model_version": version,
        "source_type": ChronicleEntry.SourceType.MANUAL,
    })
