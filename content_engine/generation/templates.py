"""Small deterministic English templates for renderer-safe content."""

from content_engine.generation.formatting import format_kickoff_spoken, format_probability
from content_engine.generation.models import (
    GeneratedCTA,
    GeneratedFact,
    GeneratedSection,
    GeneratedSectionKind,
)


DEFAULT_CTA_TEXT = "See the full match analysis in Magicscore."


def _context(match):
    return (
        f"The match is scheduled in {match.tournament.name} on "
        f"{format_kickoff_spoken(match.start_timestamp)}."
    )


def match_preview_template(match, signals):
    fixture = f"{match.home_team.name} vs {match.away_team.name}"
    title = f"{fixture} — Match Preview"
    hook = f"{match.home_team.name} face {match.away_team.name} in {match.tournament.name}."
    context = _context(match)
    sections = [
        GeneratedSection(
            kind=GeneratedSectionKind.HOOK,
            text=hook,
            facts=(GeneratedFact("fixture", fixture),),
        ),
        GeneratedSection(
            kind=GeneratedSectionKind.CONTEXT,
            text=context,
            facts=(GeneratedFact("tournament", match.tournament.name),),
        ),
    ]
    if signals:
        signal = signals[0]
        sections.append(
            GeneratedSection(
                kind=GeneratedSectionKind.PRIMARY_SIGNAL,
                text=(
                    f"Magicscore gives {signal.label} a model probability of "
                    f"{format_probability(signal.probability)}."
                ),
                facts=(GeneratedFact("prediction_signal", signal.label),),
            )
        )
    cta = GeneratedCTA(DEFAULT_CTA_TEXT)
    sections.append(GeneratedSection(GeneratedSectionKind.CTA, cta.text))
    return title, hook, tuple(sections), cta


def prediction_of_day_template(match, signals):
    primary = signals[0]
    supporting = signals[1:]
    fixture = f"{match.home_team.name} vs {match.away_team.name}"
    title = f"{fixture} — Magicscore Prediction"
    hook = (
        f"Magicscore's strongest published signal for {fixture} is {primary.label}."
    )
    sections = [
        GeneratedSection(
            kind=GeneratedSectionKind.HOOK,
            text=hook,
            facts=(GeneratedFact("fixture", fixture),),
        ),
        GeneratedSection(
            kind=GeneratedSectionKind.CONTEXT,
            text=_context(match),
            facts=(GeneratedFact("tournament", match.tournament.name),),
        ),
        GeneratedSection(
            kind=GeneratedSectionKind.PRIMARY_SIGNAL,
            text=(
                f"The model probability for {primary.label} is "
                f"{format_probability(primary.probability)}."
            ),
            facts=(GeneratedFact("prediction_signal", primary.label),),
        ),
    ]
    if supporting:
        rendered = [
            f"{signal.label} at {format_probability(signal.probability)}"
            for signal in supporting
        ]
        if len(rendered) == 1:
            text = f"Another published signal is {rendered[0]}."
        else:
            text = f"Other published signals are {rendered[0]} and {rendered[1]}."
        sections.append(
            GeneratedSection(
                kind=GeneratedSectionKind.SUPPORTING_SIGNALS,
                text=text,
                facts=tuple(
                    GeneratedFact("supporting_prediction_signal", signal.label)
                    for signal in supporting
                ),
            )
        )
    cta = GeneratedCTA(DEFAULT_CTA_TEXT)
    sections.append(GeneratedSection(GeneratedSectionKind.CTA, cta.text))
    return title, hook, tuple(sections), cta


def stat_battle_template(match, form):
    fixture = f"{match.home_team.name} vs {match.away_team.name}"
    title = f"{fixture} — Stat Battle"
    hook = f"Recent form for {match.home_team.name} and {match.away_team.name}."
    sections = [
        GeneratedSection(GeneratedSectionKind.HOOK, hook),
        GeneratedSection(
            GeneratedSectionKind.CONTEXT,
            _context(match),
            facts=(GeneratedFact("history_policy", "overall last 5 before kickoff"),),
        ),
    ]
    for label, home_value, away_value in (
        ("points per match", form.home.points_per_match, form.away.points_per_match),
        ("goals scored per match", form.home.goals_scored_per_match, form.away.goals_scored_per_match),
        ("goals conceded per match", form.home.goals_conceded_per_match, form.away.goals_conceded_per_match),
        ("win rate", f"{form.home.win_rate:g}%", f"{form.away.win_rate:g}%"),
    ):
        sections.append(
            GeneratedSection(
                GeneratedSectionKind.STAT_COMPARISON,
                f"{match.home_team.name}: {home_value} {label}. "
                f"{match.away_team.name}: {away_value} {label}.",
            )
        )
    cta = GeneratedCTA(DEFAULT_CTA_TEXT)
    sections.append(GeneratedSection(GeneratedSectionKind.CTA, cta.text))
    return title, hook, tuple(sections), cta


def post_match_review_template(match, settled_signals):
    fixture = f"{match.home_team.name} vs {match.away_team.name}"
    title = f"{fixture} — Post-match Review"
    hook = f"The pre-match Magicscore signals reviewed against the final result."
    sections = [
        GeneratedSection(GeneratedSectionKind.HOOK, hook),
        GeneratedSection(
            GeneratedSectionKind.FINAL_SCORE,
            f"{match.home_team.name} {match.home_score}–{match.away_score} "
            f"{match.away_team.name}. Full time.",
        ),
    ]
    for signal in settled_signals:
        sections.append(
            GeneratedSection(
                GeneratedSectionKind.REVIEW_SIGNAL,
                f"{signal.label} was {format_probability(signal.probability)} before kickoff. "
                f"{signal.outcome_status.title()}.",
            )
        )
    cta = GeneratedCTA(DEFAULT_CTA_TEXT)
    sections.append(GeneratedSection(GeneratedSectionKind.CTA, cta.text))
    return title, hook, tuple(sections), cta


def render_script(sections):
    return " ".join(section.text for section in sections)
