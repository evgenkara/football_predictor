"""Eligibility boundary for one canonical Round in 60 recap."""

from dataclasses import dataclass

from django.conf import settings

from football.services.round_facts import RoundFacts, RoundFactsError, RoundFactsService


@dataclass(frozen=True, slots=True)
class RoundIn60Selection:
    facts: RoundFacts

    def __post_init__(self):
        if not isinstance(self.facts, RoundFacts):
            raise TypeError("RoundFacts is required.")
        if (
            not self.facts.closed
            or not self.facts.data_quality_valid
            or not self.facts.result_matches
        ):
            raise ValueError("Round facts are not eligible for Round in 60.")


def _canonical_tournament_is_allowlisted(tournament):
    tournament_id = getattr(tournament, "pk", None)
    configured_ids = getattr(settings, "ROUND_IN_60_TOURNAMENT_ALLOWLIST", ())
    if not isinstance(configured_ids, (tuple, list, set, frozenset)):
        return False
    return any(
        isinstance(value, int)
        and not isinstance(value, bool)
        and value == tournament_id
        for value in configured_ids
    )


def select_round_in_60(
    *, tournament, season, round_number, facts_service=None
) -> RoundIn60Selection | None:
    """Return eligible authoritative facts, or None for a controlled ineligible round."""

    if not _canonical_tournament_is_allowlisted(tournament):
        return None
    service = facts_service or RoundFactsService()
    if not isinstance(service, RoundFactsService):
        raise TypeError("facts_service must be a RoundFactsService.")
    try:
        facts = service.load(
            tournament=tournament,
            season=season,
            round_number=round_number,
        )
    except RoundFactsError:
        return None
    if not facts.closed or not facts.data_quality_valid or not facts.result_matches:
        return None
    return RoundIn60Selection(facts)
