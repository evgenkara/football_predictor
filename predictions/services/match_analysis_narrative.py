from __future__ import annotations

import math
from typing import Any


RENDERER_VERSION = "match_analysis_narrative_v1.2"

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
        "section_form": "Последние доступные матчи",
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
        "section_form": "Latest Available Matches",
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
        "section_form": "Останні доступні матчі",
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


RICH_COPY = {
    "ru": {
        "standings_overall": (
            "{home}: место №{home_rank}, {home_points} оч., "
            "В-Н-П {home_w}-{home_d}-{home_l}, "
            "мячи {home_gf}:{home_ga}. "
            "{away}: место №{away_rank}, {away_points} оч., "
            "В-Н-П {away_w}-{away_d}-{away_l}, "
            "мячи {away_gf}:{away_ga}."
        ),
        "standings_split": (
            "Дома {home}: В-Н-П "
            "{home_w}-{home_d}-{home_l}, "
            "мячи {home_gf}:{home_ga}; "
            "на выезде {away}: В-Н-П "
            "{away_w}-{away_d}-{away_l}, "
            "мячи {away_gf}:{away_ga}."
        ),
        "form_full": (
            "Последние доступные матчи: "
            "{home} — {home_n} матчей, "
            "В-Н-П {home_w}-{home_d}-{home_l}, "
            "мячи {home_gf}:{home_ga}; "
            "{away} — {away_n} матчей, "
            "В-Н-П {away_w}-{away_d}-{away_l}, "
            "мячи {away_gf}:{away_ga}."
        ),
        "h2h_full": (
            "Доступная предматчевая выборка очных встреч: "
            "{count}. Победы {home} — {home_wins}, "
            "ничьи — {draws}, победы {away} — {away_wins}. "
            "Мячи — {home_goals}:{away_goals}."
        ),
    },

    "en": {
        "standings_overall": (
            "{home}: rank {home_rank}, {home_points} pts, "
            "W-D-L {home_w}-{home_d}-{home_l}, "
            "goals {home_gf}:{home_ga}. "
            "{away}: rank {away_rank}, {away_points} pts, "
            "W-D-L {away_w}-{away_d}-{away_l}, "
            "goals {away_gf}:{away_ga}."
        ),
        "standings_split": (
            "At home, {home}: W-D-L "
            "{home_w}-{home_d}-{home_l}, "
            "goals {home_gf}:{home_ga}; "
            "away from home, {away}: W-D-L "
            "{away_w}-{away_d}-{away_l}, "
            "goals {away_gf}:{away_ga}."
        ),
        "form_full": (
            "Latest available matches: "
            "{home} — {home_n} matches, "
            "W-D-L {home_w}-{home_d}-{home_l}, "
            "goals {home_gf}:{home_ga}; "
            "{away} — {away_n} matches, "
            "W-D-L {away_w}-{away_d}-{away_l}, "
            "goals {away_gf}:{away_ga}."
        ),
        "h2h_full": (
            "Available pre-match head-to-head sample: {count}. "
            "{home} wins — {home_wins}, draws — {draws}, "
            "{away} wins — {away_wins}. "
            "Goals — {home_goals}:{away_goals}."
        ),
    },

    "uk": {
        "standings_overall": (
            "{home}: місце №{home_rank}, {home_points} оч., "
            "В-Н-П {home_w}-{home_d}-{home_l}, "
            "голи {home_gf}:{home_ga}. "
            "{away}: місце №{away_rank}, {away_points} оч., "
            "В-Н-П {away_w}-{away_d}-{away_l}, "
            "голи {away_gf}:{away_ga}."
        ),
        "standings_split": (
            "Вдома {home}: В-Н-П "
            "{home_w}-{home_d}-{home_l}, "
            "голи {home_gf}:{home_ga}; "
            "на виїзді {away}: В-Н-П "
            "{away_w}-{away_d}-{away_l}, "
            "голи {away_gf}:{away_ga}."
        ),
        "form_full": (
            "Останні доступні матчі: "
            "{home} — {home_n} матчів, "
            "В-Н-П {home_w}-{home_d}-{home_l}, "
            "голи {home_gf}:{home_ga}; "
            "{away} — {away_n} матчів, "
            "В-Н-П {away_w}-{away_d}-{away_l}, "
            "голи {away_gf}:{away_ga}."
        ),
        "h2h_full": (
            "Доступна передматчева вибірка особистих зустрічей: "
            "{count}. Перемоги {home} — {home_wins}, "
            "нічиї — {draws}, перемоги {away} — {away_wins}. "
            "Голи — {home_goals}:{away_goals}."
        ),
    },
}



# All new factors describe verified pre-match aggregates; none adds a
# forecast, a probability, unseen injury news, or a causal explanation.
FACTOR_COPY = {
    "ru": {
        "title": "Ключевые факторы перед матчем",
        "form": "По последним {hn} матчам {home} набирал в среднем {hp} очка за игру, а {away} за {an} матчей — {ap}. {difference}",
        "form_home": "На этом отрезке показатели хозяев выше.",
        "form_away": "На этом отрезке показатели гостей выше.",
        "form_neutral": "По этому показателю команды близки.",
        "venue": "Домашние матчи {home} ({hn}): забито {hgf}, пропущено {hga} за игру. Выездные матчи {away} ({an}): забито {agf}, пропущено {aga} за игру.",
        "margin": "В распределении 1X2 разница между двумя наиболее вероятными исходами составляет {gap} процентных пункта. Это не гарантия результата.",
    },
    "en": {
        "title": "Key pre-match factors",
        "form": "Across the latest {hn} matches, {home} averaged {hp} points per match; {away} averaged {ap} across {an}. {difference}",
        "form_home": "The home side has the stronger record over these samples.",
        "form_away": "The away side has the stronger record over these samples.",
        "form_neutral": "The records are similar on this measure.",
        "venue": "{home} at home ({hn} matches): {hgf} scored and {hga} conceded per game. {away} away ({an} matches): {agf} scored and {aga} conceded per game.",
        "margin": "The difference between the two most likely 1X2 outcomes is {gap} percentage points. This does not guarantee the result.",
    },
    "uk": {
        "title": "Ключові фактори перед матчем",
        "form": "За останні {hn} матчів {home} набирав у середньому {hp} очка за гру, а {away} за {an} матчів — {ap}. {difference}",
        "form_home": "На цьому відрізку показники господарів вищі.",
        "form_away": "На цьому відрізку показники гостей вищі.",
        "form_neutral": "За цим показником команди близькі.",
        "venue": "Домашні матчі {home} ({hn}): забито {hgf}, пропущено {hga} за гру. Виїзні матчі {away} ({an}): забито {agf}, пропущено {aga} за гру.",
        "margin": "Різниця між двома найімовірнішими результатами 1X2 становить {gap} відсоткового пункту. Це не гарантує результату.",
    },
}


def _safe_count(value: Any) -> int | None:
    """Accept only saved integer aggregate counts, never inferred values."""
    return value if type(value) is int and 0 <= value <= 100000 else None


def _factor_bullets(payload: dict[str, Any], *, home: str,
                    away: str, language: str, form_allowed: bool) -> list[str]:
    messages = FACTOR_COPY[language]
    bullets = []
    form = payload.get("form") or {}
    h_form, a_form = form.get("home") or {}, form.get("away") or {}
    keys = ("sample_size", "wins", "draws", "losses")
    home_counts = [_safe_count(h_form.get(k)) for k in keys]
    away_counts = [_safe_count(a_form.get(k)) for k in keys]
    if (form_allowed and None not in home_counts + away_counts
            and 3 <= home_counts[0] <= 20 and 3 <= away_counts[0] <= 20
            and sum(home_counts[1:]) == home_counts[0]
            and sum(away_counts[1:]) == away_counts[0]):
        home_ppg = (3 * home_counts[1] + home_counts[2]) / home_counts[0]
        away_ppg = (3 * away_counts[1] + away_counts[2]) / away_counts[0]
        diff = home_ppg - away_ppg
        label = ("form_home" if diff >= 0.45 else
                 "form_away" if diff <= -0.45 else "form_neutral")
        bullets.append(messages["form"].format(
            hn=home_counts[0], an=away_counts[0],
            home=home, away=away,
            hp=f"{home_ppg:.2f}", ap=f"{away_ppg:.2f}",
            difference=messages[label],
        ))
    standings = payload.get("standings") or {}
    hsplit = (standings.get("home") or {}).get("home_split") or {}
    asplit = (standings.get("away") or {}).get("away_split") or {}
    keys = ("played", "goals_for", "goals_against")
    hvals = [_safe_count(hsplit.get(k)) for k in keys]
    avals = [_safe_count(asplit.get(k)) for k in keys]
    if (None not in hvals + avals and 3 <= hvals[0] <= 100
            and 3 <= avals[0] <= 100):
        bullets.append(messages["venue"].format(
            home=home, away=away, hn=hvals[0], an=avals[0],
            hgf=f"{hvals[1]/hvals[0]:.2f}",
            hga=f"{hvals[2]/hvals[0]:.2f}",
            agf=f"{avals[1]/avals[0]:.2f}",
            aga=f"{avals[2]/avals[0]:.2f}",
        ))
    prediction = payload.get("prediction") or {}
    probabilities = prediction.get("probabilities") or {}
    try:
        candidates = [float(probabilities[name])
                      for name in ("home", "draw", "away")]
    except (ValueError, TypeError, KeyError):
        candidates = []
    if (len(candidates) == 3 and all(
            math.isfinite(p) and 0 <= p <= 1 for p in candidates)
            and abs(sum(candidates) - 1) < 1e-6):
        top = sorted(candidates, reverse=True)
        bullets.append(messages["margin"].format(
            gap=f"{(top[0] - top[1]) * 100:.1f}",
        ))
    return bullets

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


def _has_fields(
    data: Any,
    fields: tuple[str, ...],
) -> bool:
    if not isinstance(data, dict):
        return False

    return all(
        data.get(field) is not None
        for field in fields
    )


def _standings_text(
    standings: dict[str, Any],
    *,
    home: str,
    away: str,
    language: str,
    copy: dict[str, str],
) -> str:
    rich = RICH_COPY[language]

    home_standing = standings.get("home") or {}
    away_standing = standings.get("away") or {}

    overall_fields = (
        "rank",
        "points",
        "win",
        "draw",
        "lose",
        "goals_for",
        "goals_against",
    )

    if (
        _has_fields(
            home_standing,
            overall_fields,
        )
        and _has_fields(
            away_standing,
            overall_fields,
        )
    ):
        text = rich["standings_overall"].format(
            home=home,
            away=away,
            home_rank=home_standing["rank"],
            home_points=home_standing["points"],
            home_w=home_standing["win"],
            home_d=home_standing["draw"],
            home_l=home_standing["lose"],
            home_gf=home_standing["goals_for"],
            home_ga=home_standing["goals_against"],
            away_rank=away_standing["rank"],
            away_points=away_standing["points"],
            away_w=away_standing["win"],
            away_d=away_standing["draw"],
            away_l=away_standing["lose"],
            away_gf=away_standing["goals_for"],
            away_ga=away_standing["goals_against"],
        )
    else:
        home_rank = home_standing.get("rank")
        away_rank = away_standing.get("rank")

        if (
            home_rank is not None
            and away_rank is not None
        ):
            text = copy["standings_both"].format(
                home=home,
                away=away,
                home_rank=home_rank,
                away_rank=away_rank,
                home_points=_points_suffix(
                    home_standing.get("points"),
                    language,
                ),
                away_points=_points_suffix(
                    away_standing.get("points"),
                    language,
                ),
            )
        else:
            text = copy["standings_available"]

    home_split = (
        home_standing.get("home_split")
        or {}
    )
    away_split = (
        away_standing.get("away_split")
        or {}
    )

    split_fields = (
        "played",
        "win",
        "draw",
        "lose",
        "goals_for",
        "goals_against",
    )

    split_available = (
        _has_fields(
            home_split,
            split_fields,
        )
        and _has_fields(
            away_split,
            split_fields,
        )
        and int(home_split["played"]) > 0
        and int(away_split["played"]) > 0
    )

    if split_available:
        text = (
            text
            + " "
            + rich["standings_split"].format(
                home=home,
                away=away,
                home_w=home_split["win"],
                home_d=home_split["draw"],
                home_l=home_split["lose"],
                home_gf=home_split["goals_for"],
                home_ga=home_split["goals_against"],
                away_w=away_split["win"],
                away_d=away_split["draw"],
                away_l=away_split["lose"],
                away_gf=away_split["goals_for"],
                away_ga=away_split["goals_against"],
            )
        )

    return text


def _form_text(
    form: Any,
    *,
    home: str,
    away: str,
    home_n: int,
    away_n: int,
    language: str,
    copy: dict[str, str],
) -> str:
    form = form or {}

    home_form = form.get("home") or {}
    away_form = form.get("away") or {}

    fields = (
        "sample_size",
        "wins",
        "draws",
        "losses",
        "goals_for",
        "goals_against",
    )

    if (
        _has_fields(
            home_form,
            fields,
        )
        and _has_fields(
            away_form,
            fields,
        )
    ):
        return RICH_COPY[
            language
        ]["form_full"].format(
            home=home,
            away=away,
            home_n=home_form["sample_size"],
            away_n=away_form["sample_size"],
            home_w=home_form["wins"],
            home_d=home_form["draws"],
            home_l=home_form["losses"],
            home_gf=home_form["goals_for"],
            home_ga=home_form["goals_against"],
            away_w=away_form["wins"],
            away_d=away_form["draws"],
            away_l=away_form["losses"],
            away_gf=away_form["goals_for"],
            away_ga=away_form["goals_against"],
        )

    return copy["form_samples"].format(
        home=home,
        away=away,
        home_n=home_n,
        away_n=away_n,
    )


def _h2h_text(
    h2h: Any,
    *,
    sample_size: int,
    home: str,
    away: str,
    language: str,
    copy: dict[str, str],
) -> str:
    h2h = h2h or {}

    fields = (
        "sample_size",
        "home_team_wins",
        "draws",
        "away_team_wins",
        "home_team_goals",
        "away_team_goals",
    )

    if _has_fields(
        h2h,
        fields,
    ):
        actual_sample = int(
            h2h["sample_size"]
        )

        if actual_sample == sample_size:
            return RICH_COPY[
                language
            ]["h2h_full"].format(
                count=actual_sample,
                home=home,
                away=away,
                home_wins=h2h[
                    "home_team_wins"
                ],
                draws=h2h["draws"],
                away_wins=h2h[
                    "away_team_wins"
                ],
                home_goals=h2h[
                    "home_team_goals"
                ],
                away_goals=h2h[
                    "away_team_goals"
                ],
            )

    return copy["h2h"].format(
        count=sample_size,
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
        sections.append(
            {
                "type": "standings",
                "title": copy["section_standings"],
                "text": _standings_text(
                    standings,
                    home=home,
                    away=away,
                    language=lang,
                    copy=copy,
                ),
            }
        )

    quality = payload.get("data_quality") or {}
    warnings = set(
        quality.get("warnings") or []
    )
    form_sample = (
        quality.get("form_sample")
        or {}
    )

    home_form_n = int(
        form_sample.get("home") or 0
    )
    away_form_n = int(
        form_sample.get("away") or 0
    )

    form_is_sufficient = (
        home_form_n > 0
        and away_form_n > 0
        and "insufficient_home_form"
        not in warnings
        and "insufficient_away_form"
        not in warnings
    )

    if form_is_sufficient:
        sections.append(
            {
                "type": "form",
                "title": copy["section_form"],
                "text": _form_text(
                    payload.get("form"),
                    home=home,
                    away=away,
                    home_n=home_form_n,
                    away_n=away_form_n,
                    language=lang,
                    copy=copy,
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
                "text": _h2h_text(
                    payload.get("h2h"),
                    sample_size=h2h_sample,
                    home=home,
                    away=away,
                    language=lang,
                    copy=copy,
                ),
            }
        )

    factor_bullets = _factor_bullets(
        payload, home=home, away=away,
        language=lang, form_allowed=form_is_sufficient,
    )
    if factor_bullets:
        sections.append({
            "type": "key_factors",
            "title": FACTOR_COPY[lang]["title"],
            "text": " ".join(factor_bullets),
            "bullets": factor_bullets,
        })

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
