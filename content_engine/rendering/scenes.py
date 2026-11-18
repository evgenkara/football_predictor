"""Pure deterministic format scene plans for the shared FC-005C motion engine."""

from content_engine.formats import get_content_format
from content_engine.rendering.models import RenderContent, Scene, SceneType, Timeline


# All scene durations are semantic, integer-frame-aligned tokens at 30 fps.
# The standard two-supporting-signal profile is exactly 20.4 seconds.
BRAND_IMPACT_MS = 1500
MATCH_IDENTITY_MS = 3800
PRIMARY_FOCUS_MS = 5000
SUPPORTING_FOCUS_MS = 3800
MATCH_CONTEXT_MS = 3600
CTA_CLOSE_MS = 2500
WEEKEND_INTRO_MS = 1500
WEEKEND_FIXTURE_MS = 4000
WEEKEND_NUMBER_ONE_MS = 5000
WEEKEND_CTA_MS = 2000
ROUND_TITLE_MS = 3000
ROUND_NUMBERS_MS = 6000
ROUND_RESULT_BOARD_MS = 6000
ROUND_HIGHLIGHT_MS = 5500
ROUND_SUMMARY_MS = 4000
ROUND_CTA_MS = 2000
ROUND_RESULTS_PER_BOARD = 5


def _timeline(specs):
    scenes = []
    start_ms = 0
    for spec in specs:
        scene = Scene(start_ms=start_ms, **spec)
        scenes.append(scene)
        start_ms += scene.duration_ms
    return Timeline(tuple(scenes))


def _base_specs(content, *, brand_duration=BRAND_IMPACT_MS, match_duration=MATCH_IDENTITY_MS):
    return [
        dict(
            scene_type=SceneType.BRAND_INTRO,
            key="brand-intro",
            eyebrow="MAGICSCORE",
            headline=content.hook,
            duration_ms=brand_duration,
        ),
        dict(
            scene_type=SceneType.MATCH_TITLE,
            key="match-title",
            eyebrow=content.match.tournament.upper(),
            headline=f"{content.match.home_team}\n{('—' if content.language == 'ru' else 'vs')}\n{content.match.away_team}",
            body=content.match.kickoff_display or content.match.kickoff_at,
            duration_ms=match_duration,
        ),
    ]


def build_prediction_of_day_timeline(content):
    if not isinstance(content, RenderContent):
        raise TypeError("RenderContent is required.")

    specs = _base_specs(content)
    if content.signals:
        primary = content.signals[0]
        specs.append(dict(
            scene_type=SceneType.PRIMARY_SIGNAL,
            key="primary-signal",
            eyebrow="ГЛАВНЫЙ СИГНАЛ" if content.language == "ru" else "PRIMARY SIGNAL",
            headline=primary.label,
            body="ВЕРОЯТНОСТЬ МОДЕЛИ" if content.language == "ru" else "MODEL PROBABILITY",
            probability=primary.probability,
            duration_ms=PRIMARY_FOCUS_MS,
            crest_role=_crest_role(primary.team, content),
        ))
        for index, signal in enumerate(content.signals[1:3], start=1):
            specs.append(dict(
                scene_type=SceneType.SUPPORTING_SIGNAL,
                key=f"supporting-signal-{index}",
                eyebrow=f"СИГНАЛ {index}" if content.language == "ru" else f"SUPPORTING SIGNAL {index}",
                headline=signal.label,
                body="ВЕРОЯТНОСТЬ МОДЕЛИ" if content.language == "ru" else "MODEL PROBABILITY",
                probability=signal.probability,
                duration_ms=SUPPORTING_FOCUS_MS,
                crest_role=_crest_role(signal.team, content),
            ))
    else:
        specs.append(dict(
            scene_type=SceneType.MATCH_CONTEXT,
            key="match-context",
            eyebrow="MATCH CONTEXT",
            headline=content.context,
            body=content.match.tournament,
            duration_ms=MATCH_CONTEXT_MS,
        ))
    specs.append(dict(
        scene_type=SceneType.CTA,
        key="cta",
        eyebrow="MAGICSCORE",
        headline=content.cta,
        duration_ms=CTA_CLOSE_MS,
    ))
    return _timeline(specs)


def build_match_preview_timeline(content):
    if not isinstance(content, RenderContent):
        raise TypeError("RenderContent is required.")
    specs = _base_specs(content)
    specs.append(dict(
        scene_type=SceneType.MATCH_CONTEXT,
        key="match-context",
        eyebrow="ПЕРЕД МАТЧЕМ" if content.language == "ru" else "MATCH CONTEXT",
        headline=content.context,
        body=content.match.tournament,
        duration_ms=7200,
    ))
    if content.signals:
        signal = content.signals[0]
        specs.append(dict(
            scene_type=SceneType.PRIMARY_SIGNAL,
            key="preview-signal",
            eyebrow="ПРОГНОЗ МОДЕЛИ" if content.language == "ru" else "MODEL SIGNAL",
            headline=signal.label,
            body="ВЕРОЯТНОСТЬ ДО МАТЧА" if content.language == "ru" else "PRE-MATCH PROBABILITY",
            probability=signal.probability,
            duration_ms=SUPPORTING_FOCUS_MS,
            crest_role=_crest_role(signal.team, content),
        ))
    specs.append(dict(
        scene_type=SceneType.CTA,
        key="cta",
        eyebrow="MAGICSCORE",
        headline=content.cta,
        duration_ms=CTA_CLOSE_MS,
    ))
    return _timeline(specs)


def build_stat_battle_timeline(content):
    data = content.format_data
    specs = _base_specs(content, match_duration=3500)
    for metric in data.metrics:
        specs.append(dict(
            scene_type=SceneType.STAT_COMPARISON,
            key=f"stat-{metric.key}",
            eyebrow=f"ПОСЛЕДНИЕ {data.window} МАТЧЕЙ" if content.language == "ru" else f"LAST {data.window} • RECENT FORM",
            headline=({"points_per_match": "ОЧКИ ЗА МАТЧ", "goals_scored_per_match": "ЗАБИТЫЕ ГОЛЫ", "goals_conceded_per_match": "ПРОПУЩЕННЫЕ ГОЛЫ", "win_rate": "ДОЛЯ ПОБЕД"}.get(metric.key, metric.label) if content.language == "ru" else metric.label),
            body=f"{content.match.home_team}  vs  {content.match.away_team}",
            duration_ms=5000,
            metric_key=metric.key,
            metric_label=metric.label,
            home_value=metric.home_value,
            away_value=metric.away_value,
            value_unit=metric.unit,
            lower_is_better=metric.lower_is_better,
        ))
    specs.append(dict(
        scene_type=SceneType.CTA,
        key="cta",
        eyebrow="ФОРМА КОМАНД • НЕ ПРОГНОЗ" if content.language == "ru" else "RECENT FORM • NOT A PREDICTION",
        headline=content.cta,
        duration_ms=CTA_CLOSE_MS,
    ))
    return _timeline(specs)


def build_post_match_review_timeline(content):
    data = content.format_data
    specs = [dict(
        scene_type=SceneType.BRAND_INTRO,
        key="brand-intro",
        eyebrow="MAGICSCORE",
        headline=content.hook,
        duration_ms=BRAND_IMPACT_MS,
    )]
    specs.append(dict(
        scene_type=SceneType.FINAL_SCORE,
        key="final-score",
        eyebrow=f"ИТОГ • {content.match.tournament.upper()}" if content.language == "ru" else f"FINAL • {content.match.tournament.upper()}",
        headline=f"{content.match.home_team}\n{data.final_score.home_score}–{data.final_score.away_score}\n{content.match.away_team}",
        body="МАТЧ ЗАВЕРШЁН" if content.language == "ru" else "FULL TIME",
        duration_ms=5000,
        home_score=data.final_score.home_score,
        away_score=data.final_score.away_score,
    ))
    for index, signal in enumerate(data.signals, start=1):
        specs.append(dict(
            scene_type=SceneType.REVIEW_SIGNAL,
            key=f"review-signal-{index}",
            eyebrow=(("ПРОГНОЗ" if index == 1 else f"СИГНАЛ {index - 1}") if content.language == "ru" else ("PRIMARY PREDICTION" if index == 1 else f"SUPPORTING PREDICTION {index - 1}")),
            headline=signal.label,
            body="ВЕРОЯТНОСТЬ ДО МАТЧА" if content.language == "ru" else "PRE-MATCH PROBABILITY",
            probability=signal.probability,
            duration_ms=5000,
            market=signal.market,
            outcome_status=signal.outcome_status,
        ))
    specs.append(dict(
        scene_type=SceneType.CTA,
        key="cta",
        eyebrow="MAGICSCORE REVIEW",
        headline=content.cta,
        duration_ms=CTA_CLOSE_MS,
    ))
    return _timeline(specs)


def build_weekend_radar_timeline(content):
    data = content.format_data
    specs = [
        dict(
            scene_type=SceneType.BRAND_INTRO,
            key="brand-intro",
            eyebrow="MAGICSCORE",
            headline="WEEKEND RADAR",
            duration_ms=BRAND_IMPACT_MS,
        ),
        dict(
            scene_type=SceneType.WEEKEND_INTRO,
            key="weekend-intro",
            eyebrow="WEEKEND RADAR",
            headline=f"{len(data.matches)} MATCHES\nTO WATCH",
            body="FRIDAY → SUNDAY",
            duration_ms=WEEKEND_INTRO_MS,
        ),
    ]
    # Payload/provenance is rank #1 first. Presentation is a countdown.
    for fixture in reversed(data.matches):
        specs.append(
            dict(
                scene_type=SceneType.WEEKEND_FIXTURE,
                key=f"weekend-match-{fixture.rank}",
                eyebrow=fixture.tournament.upper(),
                headline=f"{fixture.home_team}\n{fixture.away_team}",
                body=fixture.kickoff_display,
                duration_ms=(
                    WEEKEND_NUMBER_ONE_MS
                    if fixture.rank == 1
                    else WEEKEND_FIXTURE_MS
                ),
                rank=fixture.rank,
                home_team_id=fixture.home_team_id,
                away_team_id=fixture.away_team_id,
                probability=fixture.signal_probability,
                signal_label=fixture.signal_label,
                market=fixture.signal_market,
            )
        )
    specs.append(
        dict(
            scene_type=SceneType.CTA,
            key="cta",
            eyebrow="WEEKEND RADAR",
            headline=content.cta,
            duration_ms=WEEKEND_CTA_MS,
        )
    )
    return _timeline(specs)


def build_round_in_60_timeline(content):
    data = content.format_data
    specs = [
        dict(
            scene_type=SceneType.BRAND_INTRO,
            key="brand-intro",
            eyebrow="MAGICSCORE",
            headline="ROUND IN 60",
            duration_ms=BRAND_IMPACT_MS,
        ),
        dict(
            scene_type=SceneType.ROUND_TITLE,
            key="round-title",
            eyebrow=data.tournament.upper(),
            headline=data.tournament,
            body=data.season,
            duration_ms=ROUND_TITLE_MS,
            round_number=data.round_number,
        ),
        dict(
            scene_type=SceneType.ROUND_NUMBERS,
            key="round-numbers",
            eyebrow=f"{data.tournament.upper()} • ROUND {data.round_number}",
            headline=f"{data.total_goals} GOALS",
            body=f"{data.result_match_count} RESULTS",
            duration_ms=ROUND_NUMBERS_MS,
            round_number=data.round_number,
            result_match_count=data.result_match_count,
            total_goals=data.total_goals,
            home_wins=data.home_wins,
            away_wins=data.away_wins,
            draws=data.draws,
        ),
    ]
    pages = tuple(
        data.result_matches[index:index + ROUND_RESULTS_PER_BOARD]
        for index in range(0, len(data.result_matches), ROUND_RESULTS_PER_BOARD)
    )
    for page_index, rows in enumerate(pages, start=1):
        first_position = rows[0].position + 1
        last_position = rows[-1].position + 1
        specs.append(
            dict(
                scene_type=SceneType.ROUND_RESULTS,
                key=f"round-results-{page_index}",
                eyebrow=f"RESULTS {first_position}–{last_position}",
                headline=f"ROUND {data.round_number} SCOREBOARD",
                body=f"PAGE {page_index} OF {len(pages)}",
                duration_ms=ROUND_RESULT_BOARD_MS,
                round_number=data.round_number,
                result_rows=rows,
                result_match_count=data.result_match_count,
            )
        )
    if data.biggest_winning_margin is not None:
        result = data.biggest_winning_margin
        specs.append(
            dict(
                scene_type=SceneType.ROUND_HIGHLIGHT,
                key="biggest-margin",
                eyebrow="BIGGEST WINNING MARGIN",
                headline=f"{result.home_team}\n{result.home_score}–{result.away_score}\n{result.away_team}",
                body=f"MARGIN {abs(result.goal_difference)}",
                duration_ms=ROUND_HIGHLIGHT_MS,
                result_rows=(result,),
            )
        )
    highest = data.highest_scoring_match
    specs.append(
        dict(
            scene_type=SceneType.ROUND_HIGHLIGHT,
            key="highest-scoring",
            eyebrow="HIGHEST-SCORING MATCH",
            headline=f"{highest.home_team}\n{highest.home_score}–{highest.away_score}\n{highest.away_team}",
            body=f"{highest.total_goals} TOTAL GOALS",
            duration_ms=ROUND_HIGHLIGHT_MS,
            result_rows=(highest,),
        )
    )
    specs.extend(
        (
            dict(
                scene_type=SceneType.ROUND_SUMMARY,
                key="round-summary",
                eyebrow=f"{data.tournament.upper()} • ROUND {data.round_number}",
                headline=f"{data.result_match_count} RESULTS • {data.total_goals} GOALS",
                body="PERSISTED ROUND FACTS",
                duration_ms=ROUND_SUMMARY_MS,
                persisted_member_count=data.persisted_member_count,
                result_match_count=data.result_match_count,
                total_goals=data.total_goals,
                postponed_count=data.postponed_count,
                cancelled_count=data.cancelled_count,
                abandoned_count=data.abandoned_count,
            ),
            dict(
                scene_type=SceneType.CTA,
                key="cta",
                eyebrow="ROUND IN 60",
                headline=content.cta,
                duration_ms=ROUND_CTA_MS,
            ),
        )
    )
    return _timeline(specs)


def build_timeline(content):
    if not isinstance(content, RenderContent):
        raise TypeError("RenderContent is required.")
    return get_content_format(content.content_type).scene_plan_builder(content)


def _crest_role(team, content):
    """Use only structured signal metadata; never infer association from label text."""

    if team == content.match.home_team:
        return "home"
    if team == content.match.away_team:
        return "away"
    return "both"
