"""Deterministic, audience-specific drafts from canonical Chronicle facts."""

from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from chronicle.models import ChronicleEntry, CommunityDraft, CommunityPlatform, CommunityThread, Language
from chronicle.services.community_context import build_community_context

GENERATOR = "template_v1"
SUPPORTED_STYLES = frozenset({
    "uabets_ru", "reddit_algobetting_en", "sportsbookreview_en",
    "indiehackers_en", "covers_en", "reddit_sportsanalytics_en", "hackernews_en",
})

CATEGORY_NAMES = {
    "PREDICTIONS": ("прогнозы", "predictions"), "MILESTONE": ("этап", "milestone"),
    "MODEL": ("модель", "model"), "RELEASE": ("релиз", "release"),
    "EXPERIMENT": ("эксперимент", "experiment"), "PRODUCT": ("продукт", "product"),
    "TELEGRAM": ("Telegram", "Telegram"), "DATA": ("данные", "data"),
    "API": ("API", "API"), "ANDROID": ("Android", "Android"),
    "SYSTEM": ("система", "system"), "BUSINESS": ("проект", "project"),
}


@dataclass
class GenerationResult:
    action: str
    draft: CommunityDraft | None = None
    reason: str = ""


@dataclass
class BatchResult:
    eligible_entries: int = 0
    active_threads: int = 0
    by_thread: dict = field(default_factory=dict)
    totals: dict = field(default_factory=dict)


def _number(value, ru=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"
    return result.replace(",", " ").replace(".", ",") if ru else result


def _percent(value, ru=False):
    number = _number(value, ru)
    return f"{number}%" if number is not None else None


def _category_event(context, ru):
    event = context["canonical_event"]
    facts = context["facts"] or {}
    category = event["category"]
    name = CATEGORY_NAMES.get(category, ("обновление", "update"))[0 if ru else 1]
    threshold = _number(facts.get("settled_threshold"), ru)
    current = _number(facts.get("actual_settled_at_collection") or facts.get("current_settled"), ru)
    if category == "PREDICTIONS" and threshold:
        if ru:
            line = f"Magicscore прошёл рубеж {threshold} рассчитанных прогнозов, записанных до матчей."
            if current and current != threshold:
                line += f" На момент сбора данных уже было {current} рассчитанных прогнозов."
        else:
            line = f"Magicscore passed the {threshold} settled prospective prediction milestone."
            if current and current != threshold:
                line += f" The collection snapshot contains {current} settled predictions."
        return line
    if category == "EXPERIMENT" and threshold:
        experiment = str(facts.get("experiment") or "Magicscore")
        if ru:
            line = f"Эксперимент {experiment} прошёл рубеж {threshold} рассчитанных подборок."
            if current and current != threshold:
                line += f" На момент сбора данных их было {current}."
        else:
            line = f"The {experiment} experiment passed {threshold} settled picks."
            if current and current != threshold:
                line += f" The collection snapshot includes {current}."
        return line
    customer_threshold = _number(facts.get("customer_threshold"), ru)
    customers = _number(facts.get("current_customers"), ru)
    if category == "TELEGRAM" and customer_threshold:
        if ru:
            line = f"Telegram-проект Magicscore прошёл рубеж {customer_threshold} зарегистрированных пользователей."
            if customers and customers != customer_threshold:
                line += f" Сейчас в записи {customers}."
        else:
            line = f"The Magicscore Telegram product passed {customer_threshold} registered users."
            if customers and customers != customer_threshold:
                line += f" The recorded count is {customers}."
        return line
    version = facts.get("version") or event.get("model_version")
    if category == "RELEASE" and version:
        return f"Вышла версия Magicscore {version}." if ru else f"Magicscore version {version} was released."
    if category == "MODEL" and version:
        return f"Обновлена модель Magicscore {version}." if ru else f"Magicscore model {version} was updated."
    # Manual records may have only an English canonical title. Use known
    # structured identifiers in Russian copy; otherwise stay category-level.
    if ru:
        identifier = next((facts[key] for key in ("component", "feature", "dataset")
                           if isinstance(facts.get(key), str) and facts[key].strip()), None)
        return f"Обновление Magicscore ({name}): {identifier}." if identifier else f"Обновление Magicscore: {name}."
    title = event.get("title", "").strip()
    if title:
        return title.rstrip(".") + "."
    return f"Magicscore {name} update."


def _metric_lines(context, ru, *, detail):
    metrics = context["metrics"] or {}
    facts = context["facts"] or {}
    scope = metrics.get("scope", "")
    threshold = facts.get("settled_threshold")
    current_count = facts.get("actual_settled_at_collection") or facts.get("current_settled")
    snapshot = (isinstance(scope, str) and scope.startswith("current_")) or (
        threshold is not None and current_count is not None and current_count != threshold)
    lines = []
    accuracy = _percent(metrics.get("accuracy"), ru)
    hit_rate = _percent(metrics.get("hit_rate"), ru)
    roi = _percent(metrics.get("roi"), ru)
    wins = _number(metrics.get("wins") if metrics.get("wins") is not None else facts.get("wins"), ru)
    losses = _number(metrics.get("losses") if metrics.get("losses") is not None else facts.get("losses"), ru)
    sample = _number(facts.get("actual_settled_at_collection") or facts.get("current_settled") or facts.get("settled"), ru)
    if snapshot and any((accuracy, hit_rate, roi, wins, losses)):
        if ru:
            lines.append(f"Показатели текущего среза ({sample} рассчитанных), а не момента прохождения рубежа:" if sample else "Показатели текущего среза, а не момента прохождения рубежа:")
        else:
            lines.append(f"Current collection snapshot ({sample} settled), not the threshold crossing:" if sample else "Current collection snapshot, not the threshold crossing:")
    if sample and not snapshot:
        lines.append(f"Рассчитано: {sample}." if ru else f"Settled sample: {sample}.")
    if accuracy:
        lines.append(f"Доля верных прогнозов: {accuracy}." if ru else f"Prediction accuracy: {accuracy}.")
    if hit_rate:
        lines.append(f"Доля успешных подборок: {hit_rate}." if ru else f"Pick hit rate: {hit_rate}.")
    if wins is not None and losses is not None and detail:
        lines.append(f"Успехи / неудачи: {wins} / {losses}." if ru else f"Wins / losses: {wins} / {losses}.")
    if roi and detail == "betting":
        lines.append(f"ROI эксперимента: {roi}." if ru else f"Experiment ROI: {roi}.")
    if detail == "betting":
        odds = _number(metrics.get("average_odds"), ru)
        if odds:
            lines.append(f"Средний коэффициент: {odds}." if ru else f"Average odds: {odds}.")
    return lines


def _render(context):
    language = context["effective_language"]
    style = context["effective_style_profile"]
    if style not in SUPPORTED_STYLES:
        raise ValueError(f"Unsupported community style profile: {style}")
    if language not in (Language.RU, Language.EN):
        raise ValueError(f"Unsupported community language: {language}")
    ru = language == Language.RU
    event = _category_event(context, ru)
    category = context["canonical_event"]["category"]
    details = {
        "uabets_ru": "betting", "reddit_algobetting_en": "betting",
        "sportsbookreview_en": "betting", "covers_en": "betting",
        "reddit_sportsanalytics_en": "analytics", "indiehackers_en": "brief",
        "hackernews_en": "analytics",
    }
    metrics = _metric_lines(context, ru, detail=details[style])
    version = context["canonical_event"].get("model_version")
    if style == "uabets_ru":
        intro = "Небольшое обновление по Magicscore." if ru else "A quick Magicscore update."
        outro = "Magicscore — мой проект с прогнозами футбольных матчей. Продолжаю фиксировать результаты на будущих матчах; выборка и ограничения важны." if ru else "I build Magicscore to track football forecasts on upcoming matches. The sample and its limitations matter."
    elif style == "reddit_algobetting_en":
        intro = "Forward-testing update for my football probability model, Magicscore." if not ru else "Обновление форвард-теста моей футбольной вероятностной модели Magicscore."
        outro = "These are prospective records, not backtest results. Sample size and calibration still need monitoring; this snapshot does not describe performance at an earlier threshold." if not ru else "Это проспективные записи, не бэктест. Продолжаю следить за размером выборки и калибровкой; текущий срез не описывает показатели в момент прежнего рубежа."
    elif style == "reddit_sportsanalytics_en":
        intro = "A football forecasting evaluation update from Magicscore." if not ru else "Обновление оценки футбольных прогнозов Magicscore."
        outro = "I am tracking probabilistic forecasts against settled matches. The next evaluation step is to inspect calibration and performance by segment as the sample grows." if not ru else "Сравниваю вероятностные прогнозы с завершёнными матчами. Дальше проверю калибровку и результаты по сегментам по мере роста выборки."
    elif style == "indiehackers_en":
        intro = "Building Magicscore in public: a new product milestone." if not ru else "Разрабатываю Magicscore открыто: новый этап проекта."
        outro = "The useful lesson is to keep product claims tied to tracked outcomes. Next I will make the result history easier to inspect." if not ru else "Главный урок — связывать продуктовые заявления с отслеживаемыми результатами. Следующий шаг — сделать историю результатов удобнее для просмотра."
    elif style == "sportsbookreview_en":
        intro = "Quick update on the Magicscore football picks I have been tracking." if not ru else "Короткое обновление по отслеживаемым футбольным прогнозам Magicscore."
        outro = "I am recording predictions before matches and checking settled results. This is a running test, so the sample can change." if not ru else "Записываю прогнозы до матчей и проверяю итоги. Тест продолжается, поэтому показатели могут измениться."
    elif style == "covers_en":
        intro = "A practical update from my football prediction log." if not ru else "Практическое обновление из журнала моих футбольных прогнозов."
        outro = "Sharing the tracked result here for discussion; I will keep following the settled sample." if not ru else "Делюсь отслеживаемым результатом для обсуждения и продолжу вести выборку."
    else:  # hackernews_en
        intro = "I am building Magicscore, a football prediction system with a recorded evaluation pipeline." if not ru else "Разрабатываю Magicscore — систему футбольных прогнозов с фиксируемой оценкой результатов."
        outro = "The engineering focus is traceable inputs, prospective snapshots and reproducible outcome checks. The next step is improving how those records are exposed in the product." if not ru else "Инженерный фокус — прослеживаемые данные, проспективные срезы и воспроизводимая проверка исходов. Дальше улучшу отображение этих записей в продукте."
    body = "\n\n".join(part for part in (intro, event, "\n".join(metrics), outro) if part)
    title = {
        "uabets_ru": "Обновление Magicscore" if ru else "Magicscore update",
        "reddit_algobetting_en": "Magicscore forward-testing update" if not ru else "Форвард-тест Magicscore",
        "reddit_sportsanalytics_en": "Football forecasting evaluation" if not ru else "Оценка футбольных прогнозов",
        "indiehackers_en": "Building Magicscore: a new milestone" if not ru else "Новый этап Magicscore",
        "sportsbookreview_en": "Magicscore tracked results" if not ru else "Результаты Magicscore",
        "covers_en": "Football prediction log update" if not ru else "Обновление прогноза матчей",
        "hackernews_en": "Magicscore prediction system update" if not ru else "Обновление системы Magicscore",
    }[style]
    return title, body


def _build_draft(entry, thread):
    context = build_community_context(entry, thread)
    title, body = _render(context)
    policy = thread.platform.link_policy
    link_context = (policy == CommunityPlatform.LinkPolicy.ALLOWED and thread.links_allowed is True)
    facts = entry.facts or {}
    threshold = facts.get("settled_threshold")
    current_count = facts.get("actual_settled_at_collection") or facts.get("current_settled")
    snapshot = str((entry.metrics or {}).get("scope", "")).startswith("current_") or (
        threshold is not None and current_count is not None and current_count != threshold)
    metadata = {
        "generator": GENERATOR,
        "entry_event_key": entry.event_key,
        "language": context["effective_language"],
        "style_profile": context["effective_style_profile"],
        "generated_from_metrics_snapshot": snapshot,
        "acquisition": {"code": thread.acquisition_code, "link_placeholder": "{magicscore_acquisition_url}"} if link_context and thread.acquisition_code else None,
    }
    return CommunityDraft(chronicle_entry=entry, thread=thread, language=context["effective_language"],
                          style_profile=context["effective_style_profile"], title=title, body=body,
                          generator_metadata=metadata)


def generate_community_draft(entry, thread, *, force=False, dry_run=False):
    """Generate one draft; return action and draft. Force only replaces DRAFT/SKIPPED."""
    if entry.visibility != ChronicleEntry.Visibility.PUBLIC:
        return GenerationResult("skipped", reason="entry is not PUBLIC")
    if thread.status != CommunityThread.Status.ACTIVE or not thread.platform.active:
        return GenerationResult("skipped", reason="thread or platform is inactive")
    with transaction.atomic():
        existing = (CommunityDraft.objects.select_for_update()
                    .filter(chronicle_entry=entry, thread=thread).first())
        if existing and existing.status in (CommunityDraft.Status.REVIEWED, CommunityDraft.Status.PUBLISHED):
            return GenerationResult("skipped", existing, "human-reviewed or published")
        if existing and not force:
            return GenerationResult("existing", existing)
        candidate = _build_draft(entry, thread)
        if dry_run:
            return GenerationResult("would_update" if existing else "would_create", candidate)
        if existing:
            for name in ("language", "style_profile", "title", "body", "generator_metadata"):
                setattr(existing, name, getattr(candidate, name))
            existing.generated_at = timezone.now()
            existing.status = CommunityDraft.Status.DRAFT
            existing.save(update_fields=["language", "style_profile", "title", "body", "generator_metadata",
                                         "generated_at", "status", "updated_at"])
            return GenerationResult("updated", existing)
        draft, created = CommunityDraft.objects.get_or_create(
            chronicle_entry=entry, thread=thread,
            defaults={"language": candidate.language, "style_profile": candidate.style_profile,
                      "title": candidate.title, "body": candidate.body,
                      "generator_metadata": candidate.generator_metadata})
        return GenerationResult("created" if created else "existing", draft)


def generate_pending_community_drafts(*, event_key=None, platform=None, thread_id=None,
                                      dry_run=False, force=False):
    """Generate eligible event/thread pairs; explicit ACTIVE threads are targets."""
    entries = ChronicleEntry.objects.filter(visibility=ChronicleEntry.Visibility.PUBLIC)
    if event_key:
        entries = entries.filter(event_key=event_key)
    entries = list(entries.order_by("occurred_at", "pk"))
    threads = CommunityThread.objects.select_related("platform").filter(
        status=CommunityThread.Status.ACTIVE, platform__active=True)
    if platform:
        threads = threads.filter(platform__slug=platform)
    if thread_id:
        threads = threads.filter(pk=thread_id)
    threads = list(threads.order_by("platform__name", "name", "pk"))
    result = BatchResult(eligible_entries=len(entries), active_threads=len(threads))
    for thread in threads:
        counts = result.by_thread[thread.pk] = {"thread": thread, "created": 0, "updated": 0,
                                                  "existing": 0, "skipped": 0, "would_create": 0,
                                                  "would_update": 0}
        for entry in entries:
            outcome = generate_community_draft(entry, thread, force=force, dry_run=dry_run)
            counts[outcome.action] += 1
            result.totals[outcome.action] = result.totals.get(outcome.action, 0) + 1
    return result
