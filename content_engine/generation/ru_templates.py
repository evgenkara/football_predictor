"""Deterministic Russian narration copy. Probabilities come only from frozen snapshots."""

from dataclasses import replace
from zoneinfo import ZoneInfo
from content_engine.generation.formatting import format_probability
from content_engine.generation.models import (
    GeneratedCTA, GeneratedFact, GeneratedSection, GeneratedSectionKind as K,
)

CTA = "Полный разбор — на Magicscore.pro."
RU_GENERATOR_VERSION = "editorial-ru.v1"


def localized_signal(signal, match):
    """Change label only; market/selection/line/probability remain immutable."""
    if signal.market == "match_result":
        label = {
            "home": f"Победа {match.home_team.name}",
            "away": f"Победа {match.away_team.name}",
            "draw": "Ничья",
        }[signal.selection]
    elif signal.market == "both_teams_to_score":
        label = {"yes": "Обе забьют: да", "no": "Обе забьют: нет"}[signal.selection]
    elif signal.market in {"total_goals", "team_totals"}:
        direction = {"over": "Больше", "under": "Меньше"}[signal.selection]
        prefix = f"{signal.team}: " if signal.market == "team_totals" else ""
        label = f"{prefix}{direction} {signal.line} гола"
    else:
        raise ValueError("Unsupported prediction market for Russian narration.")
    return replace(signal, label=label)


def _section(kind, text, facts=()):
    return GeneratedSection(kind=kind, text=text, facts=tuple(facts))


def _context(match):
    start = match.start_timestamp.astimezone(ZoneInfo("Europe/Kyiv"))
    return f"Турнир: {match.tournament.name}. Начало {start:%d.%m в %H:%M} по Киеву."


def _open(match, kind):
    fixture = f"{match.home_team.name} — {match.away_team.name}"
    title = f"{fixture} | {kind}"
    hook = f"Разбираем встречу {fixture}."
    sections = [
        _section(K.HOOK, hook, (GeneratedFact("fixture", fixture),)),
        _section(K.CONTEXT, _context(match)),
    ]
    return title, hook, sections


def _finish(title, hook, sections):
    cta = GeneratedCTA(CTA)
    sections.append(_section(K.CTA, CTA))
    return title, hook, tuple(sections), cta


def match_preview_ru(match, signals):
    title, hook, sections = _open(match, "Перед матчем")
    if signals:
        main = signals[0]
        sections.append(_section(
            K.PRIMARY_SIGNAL,
            f"Модель Magicscore оценивает исход «{main.label}» "
            f"в {format_probability(main.probability)}.",
        ))
    return _finish(title, hook, sections)


def prediction_of_day_ru(match, signals):
    if not signals:
        raise ValueError("A prediction must contain real published signals.")
    title, hook, sections = _open(match, "Прогноз Magicscore")
    main = signals[0]
    sections.append(_section(
        K.PRIMARY_SIGNAL,
        f"Главный сигнал: {main.label}. Вероятность "
        f"{format_probability(main.probability)}.",
    ))
    if len(signals) > 1:
        text = "; ".join(
            f"{s.label}: {format_probability(s.probability)}" for s in signals[1:]
        )
        sections.append(_section(K.SUPPORTING_SIGNALS, f"Дополнительные сигналы: {text}."))
    return _finish(title, hook, sections)


def stat_battle_ru(match, form):
    title, hook, sections = _open(match, "Сравнение формы")
    metrics = (
        ("Очки за матч", form.home.points_per_match, form.away.points_per_match, ""),
        ("Забитые голы", form.home.goals_scored_per_match, form.away.goals_scored_per_match, ""),
        ("Пропущенные голы", form.home.goals_conceded_per_match, form.away.goals_conceded_per_match, ""),
        ("Доля побед", form.home.win_rate, form.away.win_rate, "%"),
    )
    for name, home, away, suffix in metrics:
        sections.append(_section(
            K.STAT_COMPARISON,
            f"{name} за последние пять игр: "
            f"{match.home_team.name} — {home:g}{suffix}, "
            f"{match.away_team.name} — {away:g}{suffix}.",
        ))
    return _finish(title, hook, sections)


def post_match_ru(match, settled):
    fixture = f"{match.home_team.name} — {match.away_team.name}"
    title = f"{fixture} | После матча"
    hook = f"Проверяем прогноз Magicscore на матч {fixture}."
    sections = [
        _section(K.HOOK, hook),
        _section(K.FINAL_SCORE, f"Итог встречи {fixture}: {match.home_score}:{match.away_score}."),
    ]
    for signal in settled:
        verdict = "Сигнал подтвердился" if signal.outcome_status == "correct" else "Сигнал не подтвердился"
        sections.append(_section(
            K.REVIEW_SIGNAL,
            f"{signal.label}: до матча модель давала "
            f"{format_probability(signal.probability)}. {verdict}.",
        ))
    return _finish(title, hook, sections)
