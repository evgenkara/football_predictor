from __future__ import annotations

from typing import Any


RENDERER_VERSION = "match_analysis_narrative_v1"

SUPPORTED_LANGUAGES = {"ru", "en", "uk"}
LANGUAGE_ALIASES = {
    "ru": "ru",
    "en": "en",
    "uk": "uk",
    "ua": "uk",
}


COPY = {
    "ru": {
        "generic_home": "хозяева",
        "generic_away": "гости",

        "title": "{home} — {away}: прогноз и анализ Magicscore",

        "section_model": "Прогноз Magicscore",
        "section_standings": "Положение команд",
        "section_form": "Последние матчи",
        "section_h2h": "Очные встречи",
        "section_pick": "Official Pick",

        "home_outcome": "победа {home}",
        "draw_outcome": "ничья",
        "away_outcome": "победа {away}",

        "summary": (
            "Наиболее вероятный исход по модели Magicscore — "
            "{outcome}. Модельная вероятность — {probability}%."
        ),
        "summary_no_probability": (
            "Наиболее вероятный исход по модели Magicscore — "
            "{outcome}."
        ),
        "no_prediction": (
            "Production-прогноз Magicscore для этого матча "
            "в доступном предматчевом срезе отсутствует."
        ),

        "model_text": (
            "Основной прогноз модели — {outcome}. "
            "Вероятности 1X2: хозяева {home_p}%, "
            "ничья {draw_p}%, гости {away_p}%."
        ),

        "standings_both": (
            "Перед матчем {home} занимает {home_rank}-е место"
            "{home_points}, а {away} — {away_rank}-е место"
            "{away_points}."
        ),
        "standings_available": (
            "Предматчевые данные турнирной таблицы доступны "
            "и включены в структурированный анализ."
        ),

        "form_samples": (
            "Для обеих команд доступна предматчевая история "
            "последних матчей: {home} — {home_n}, "
            "{away} — {away_n}."
        ),

        "h2h": (
            "В анализ включены предыдущие очные встречи, "
            "доступные до начала матча: {count}."
        ),

        "pick_basic": (
            "Зафиксирован Official Pick: {selection}."
        ),
        "pick_odds": (
            "Зафиксирован Official Pick: {selection}. "
            "Предматчевый коэффициент — {odds}."
        ),

        "conclusion": (
            "Итоговый прогноз Magicscore — {outcome}. "
            "Дополнительный контекст учитывается только при "
            "наличии подтверждённых предматчевых данных."
        ),
        "conclusion_no_prediction": (
            "Без production-прогноза Magicscore система "
            "не формирует направленный итоговый прогноз."
        ),

        "quality_good": (
            "Основные предматчевые блоки данных доступны."
        ),
        "quality_limited": (
            "Анализ ограничен полнотой доступных "
            "предматчевых данных: {details}."
        ),

        "quality_official_pick_missing": (
            "Official Pick отсутствует"
        ),
        "quality_home_form": (
            "недостаточно данных о последних матчах хозяев"
        ),
        "quality_away_form": (
            "недостаточно данных о последних матчах гостей"
        ),
        "quality_h2h": (
            "нет доступных очных встреч"
        ),
        "quality_standings": (
            "нет доступной турнирной таблицы"
        ),
        "quality_generic": (
            "часть контекстных данных недоступна"
        ),
    },

    "en": {
        "generic_home": "the home team",
        "generic_away": "the away team",

        "title": "{home} vs {away}: Magicscore Prediction & Analysis",

        "section_model": "Magicscore Prediction",
        "section_standings": "League Standings",
        "section_form": "Recent Matches",
        "section_h2h": "Head-to-Head",
        "section_pick": "Official Pick",

        "home_outcome": "{home} to win",
        "draw_outcome": "a draw",
        "away_outcome": "{away} to win",

        "summary": (
            "The most likely result according to the "
            "Magicscore model is {outcome}. "
            "Model probability — {probability}%."
        ),
        "summary_no_probability": (
            "The most likely result according to the "
            "Magicscore model is {outcome}."
        ),
        "no_prediction": (
            "No Magicscore production prediction is available "
            "in the current pre-match snapshot."
        ),

        "model_text": (
            "The main model prediction is {outcome}. "
            "1X2 probabilities: home {home_p}%, "
            "draw {draw_p}%, away {away_p}%."
        ),

        "standings_both": (
            "Before kickoff, {home} is ranked {home_rank}"
            "{home_points}, while {away} is ranked "
            "{away_rank}{away_points}."
        ),
        "standings_available": (
            "Pre-match league-table data is available "
            "and included in the structured analysis."
        ),

        "form_samples": (
            "Pre-match recent-match history is available "
            "for both teams: {home} — {home_n}, "
            "{away} — {away_n}."
        ),

        "h2h": (
            "The analysis includes {count} previous "
            "head-to-head meetings available before kickoff."
        ),

        "pick_basic": (
            "Official Pick: {selection}."
        ),
        "pick_odds": (
            "Official Pick: {selection}. "
            "Frozen pre-match odds — {odds}."
        ),

        "conclusion": (
            "Magicscore prediction — {outcome}. "
            "Additional context is used only when verified "
            "pre-match data is available."
        ),
        "conclusion_no_prediction": (
            "Without a Magicscore production prediction, "
            "the system does not produce a directional conclusion."
        ),

        "quality_good": (
            "The main pre-match data blocks are available."
        ),
        "quality_limited": (
            "The analysis is limited by pre-match data coverage: "
            "{details}."
        ),

        "quality_official_pick_missing": (
            "no Official Pick is available"
        ),
        "quality_home_form": (
            "insufficient recent-match data for the home team"
        ),
        "quality_away_form": (
            "insufficient recent-match data for the away team"
        ),
        "quality_h2h": (
            "no head-to-head meetings are available"
        ),
        "quality_standings": (
            "league standings are unavailable"
        ),
        "quality_generic": (
            "some contextual data is unavailable"
        ),
    },

    "uk": {
        "generic_home": "господарі",
        "generic_away": "гості",

        "title": "{home} — {away}: прогноз та аналіз Magicscore",

        "section_model": "Прогноз Magicscore",
        "section_standings": "Положення команд",
        "section_form": "Останні матчі",
        "section_h2h": "Особисті зустрічі",
        "section_pick": "Official Pick",

        "home_outcome": "перемога {home}",
        "draw_outcome": "нічия",
        "away_outcome": "перемога {away}",

        "summary": (
            "Найімовірніший результат за моделлю Magicscore — "
            "{outcome}. Модельна ймовірність — {probability}%."
        ),
        "summary_no_probability": (
            "Найімовірніший результат за моделлю Magicscore — "
            "{outcome}."
        ),
        "no_prediction": (
            "Production-прогноз Magicscore для цього матчу "
            "у доступному передматчевому зрізі відсутній."
        ),

        "model_text": (
            "Основний прогноз моделі — {outcome}. "
            "Ймовірності 1X2: господарі {home_p}%, "
            "нічия {draw_p}%, гості {away_p}%."
        ),

        "standings_both": (
            "Перед матчем {home} займає {home_rank}-е місце"
            "{home_points}, а {away} — {away_rank}-е місце"
            "{away_points}."
        ),
        "standings_available": (
            "Передматчеві дані турнірної таблиці доступні "
            "та включені до структурованого аналізу."
        ),

        "form_samples": (
            "Для обох команд доступна передматчева історія "
            "останніх матчів: {home} — {home_n}, "
            "{away} — {away_n}."
        ),

        "h2h": (
            "До аналізу включено попередні особисті зустрічі, "
            "доступні до початку матчу: {count}."
        ),

        "pick_basic": (
            "Зафіксовано Official Pick: {selection}."
        ),
        "pick_odds": (
            "Зафіксовано Official Pick: {selection}. "
            "Передматчевий коефіцієнт — {odds}."
        ),

        "conclusion": (
            "Підсумковий прогноз Magicscore — {outcome}. "
            "Додатковий контекст враховується лише за наявності "
            "підтверджених передматчевих даних."
        ),
        "conclusion_no_prediction": (
            "Без production-прогнозу Magicscore система "
            "не формує спрямований підсумковий прогноз."
        ),

        "quality_good": (
            "Основні передматчеві блоки даних доступні."
        ),
        "quality_limited": (
            "Аналіз обмежений повнотою доступних "
            "передматчевих даних: {details}."
        ),

        "quality_official_pick_missing": (
            "Official Pick відсутній"
        ),
        "quality_home_form": (
            "недостатньо даних про останні матчі господарів"
        ),
        "quality_away_form": (
            "недостатньо даних про останні матчі гостей"
        ),
        "quality_h2h": (
            "немає доступних особистих зустрічей"
        ),
        "quality_standings": (
            "немає доступної турнірної таблиці"
        ),
        "quality_generic": (
            "частина контекстних даних недоступна"
        ),
    },
}


WARNING_COPY_KEYS = {
    "insufficient_home_form": "quality_home_form",
    "insufficient_away_form": "quality_away_form",
    "no_h2h": "quality_h2h",
    "standings_missing": "quality_standings",
}


NON_QUALITY_WARNINGS = {
    "official_pick_missing",
}


def _language(language: str | None) -> str:
    normalized = (language or "ru").lower()
    return LANGUAGE_ALIASES.get(normalized, "ru")


def _percent(value: Any) -> str | None:
    if value is None:
        return None

    try:
        number = float(value) * 100
    except (TypeError, ValueError):
        return None

    return f"{number:.1f}".rstrip("0").rstrip(".")


def _odds(value: Any) -> str | None:
    if value is None:
        return None

    try:
        number = float(value)
    except (TypeError, ValueError):
        return None

    return f"{number:.2f}"


def _points_suffix(
    points: Any,
    language: str,
) -> str:
    if points is None:
        return ""

    if language == "ru":
        return f" ({points} оч.)"

    if language == "uk":
        return f" ({points} оч.)"

    return f" ({points} pts)"


def _team_names(
    payload: dict[str, Any],
    copy: dict[str, str],
) -> tuple[str, str]:
    match = payload.get("match") or {}

    home = (
        (match.get("home") or {}).get("name")
        or copy["generic_home"]
    )
    away = (
        (match.get("away") or {}).get("name")
        or copy["generic_away"]
    )

    return str(home), str(away)


def _outcome_text(
    prediction: dict[str, Any],
    *,
    home: str,
    away: str,
    copy: dict[str, str],
) -> tuple[str | None, str | None]:
    outcome = prediction.get("outcome")

    probabilities = prediction.get("probabilities") or {}

    if outcome == "H":
        return (
            copy["home_outcome"].format(home=home),
            _percent(probabilities.get("home")),
        )

    if outcome == "D":
        return (
            copy["draw_outcome"],
            _percent(probabilities.get("draw")),
        )

    if outcome == "A":
        return (
            copy["away_outcome"].format(away=away),
            _percent(probabilities.get("away")),
        )

    return None, None


def _quality_note(
    payload: dict[str, Any],
    *,
    copy: dict[str, str],
) -> str:
    quality = payload.get("data_quality") or {}
    warnings = [
        warning
        for warning in (
            quality.get("warnings") or []
        )
        if warning not in NON_QUALITY_WARNINGS
    ]

    if not warnings:
        return copy["quality_good"]

    details = []
    seen = set()

    for warning in warnings:
        copy_key = WARNING_COPY_KEYS.get(
            warning,
            "quality_generic",
        )

        text = copy[copy_key]

        if text not in seen:
            details.append(text)
            seen.add(text)

    return copy["quality_limited"].format(
        details=", ".join(details)
    )


def render_match_analysis_narrative(
    payload: dict[str, Any],
    *,
    language: str = "ru",
) -> dict[str, Any]:
    lang = _language(language)
    copy = COPY[lang]

    home, away = _team_names(
        payload,
        copy,
    )

    title = copy["title"].format(
        home=home,
        away=away,
    )

    sections = []

    prediction = payload.get("prediction")

    outcome_text = None
    outcome_probability = None

    if prediction:
        outcome_text, outcome_probability = _outcome_text(
            prediction,
            home=home,
            away=away,
            copy=copy,
        )

    if prediction and outcome_text:
        if outcome_probability is not None:
            summary = copy["summary"].format(
                outcome=outcome_text,
                probability=outcome_probability,
            )
        else:
            summary = copy["summary_no_probability"].format(
                outcome=outcome_text,
            )

        probabilities = prediction.get("probabilities") or {}

        home_p = _percent(probabilities.get("home"))
        draw_p = _percent(probabilities.get("draw"))
        away_p = _percent(probabilities.get("away"))

        if None not in (home_p, draw_p, away_p):
            sections.append(
                {
                    "type": "model_view",
                    "title": copy["section_model"],
                    "text": copy["model_text"].format(
                        outcome=outcome_text,
                        home_p=home_p,
                        draw_p=draw_p,
                        away_p=away_p,
                    ),
                }
            )

        conclusion = copy["conclusion"].format(
            outcome=outcome_text,
        )

    else:
        summary = copy["no_prediction"]
        conclusion = copy["conclusion_no_prediction"]

    standings = payload.get("standings")

    if standings:
        home_standing = standings.get("home") or {}
        away_standing = standings.get("away") or {}

        home_rank = home_standing.get("rank")
        away_rank = away_standing.get("rank")

        if home_rank is not None and away_rank is not None:
            text = copy["standings_both"].format(
                home=home,
                away=away,
                home_rank=home_rank,
                away_rank=away_rank,
                home_points=_points_suffix(
                    home_standing.get("points"),
                    lang,
                ),
                away_points=_points_suffix(
                    away_standing.get("points"),
                    lang,
                ),
            )
        else:
            text = copy["standings_available"]

        sections.append(
            {
                "type": "standings",
                "title": copy["section_standings"],
                "text": text,
            }
        )

    quality = payload.get("data_quality") or {}
    warnings = set(quality.get("warnings") or [])
    form_sample = quality.get("form_sample") or {}

    home_form_n = int(form_sample.get("home") or 0)
    away_form_n = int(form_sample.get("away") or 0)

    form_is_sufficient = (
        home_form_n > 0
        and away_form_n > 0
        and "insufficient_home_form" not in warnings
        and "insufficient_away_form" not in warnings
    )

    if form_is_sufficient:
        sections.append(
            {
                "type": "form",
                "title": copy["section_form"],
                "text": copy["form_samples"].format(
                    home=home,
                    away=away,
                    home_n=home_form_n,
                    away_n=away_form_n,
                ),
            }
        )

    h2h_sample = int(
        quality.get("h2h_sample") or 0
    )

    if (
        h2h_sample > 0
        and "no_h2h" not in warnings
    ):
        sections.append(
            {
                "type": "h2h",
                "title": copy["section_h2h"],
                "text": copy["h2h"].format(
                    count=h2h_sample,
                ),
            }
        )

    official_pick = payload.get("official_pick")

    if official_pick:
        selection = (
            official_pick.get("selection_label")
            or official_pick.get("selection")
        )

        if selection:
            odds = _odds(
                official_pick.get("frozen_odds")
            )

            if odds is None:
                odds = _odds(
                    official_pick.get(
                        "bookmaker_odds"
                    )
                )

            if odds is not None:
                text = copy["pick_odds"].format(
                    selection=selection,
                    odds=odds,
                )
            else:
                text = copy["pick_basic"].format(
                    selection=selection,
                )

            sections.append(
                {
                    "type": "official_pick",
                    "title": copy["section_pick"],
                    "text": text,
                }
            )

    return {
        "schema_version": 1,
        "renderer_version": RENDERER_VERSION,
        "deterministic": True,
        "language": lang,
        "analysis_as_of": payload.get(
            "analysis_as_of"
        ),
        "title": title,
        "summary": summary,
        "sections": sections,
        "conclusion": conclusion,
        "data_quality_note": _quality_note(
            payload,
            copy=copy,
        ),
    }
