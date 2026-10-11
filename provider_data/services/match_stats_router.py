from __future__ import annotations

from dataclasses import dataclass, field

from football.models import MatchStatistics
from provider_data.models import (
    Provider,
    ProviderMatchStatisticsObservation,
)


STAT_FIELDS = (
    "home_shots",
    "away_shots",
    "home_shots_on_goal",
    "away_shots_on_goal",
    "home_shots_off_goal",
    "away_shots_off_goal",
    "home_blocked_shots",
    "away_blocked_shots",
    "home_shots_inside_box",
    "away_shots_inside_box",
    "home_shots_outside_box",
    "away_shots_outside_box",
    "home_possession",
    "away_possession",
    "home_corners",
    "away_corners",
    "home_offsides",
    "away_offsides",
    "home_fouls",
    "away_fouls",
    "home_yellow_cards",
    "away_yellow_cards",
    "home_red_cards",
    "away_red_cards",
    "home_goalkeeper_saves",
    "away_goalkeeper_saves",
    "home_passes",
    "away_passes",
    "home_passes_accurate",
    "away_passes_accurate",
)


CORE_FIELDS = (
    "home_shots",
    "away_shots",
    "home_shots_on_goal",
    "away_shots_on_goal",
    "home_shots_off_goal",
    "away_shots_off_goal",
    "home_blocked_shots",
    "away_blocked_shots",
    "home_shots_inside_box",
    "away_shots_inside_box",
    "home_shots_outside_box",
    "away_shots_outside_box",
    "home_possession",
    "away_possession",
    "home_corners",
    "away_corners",
    "home_fouls",
    "away_fouls",
    "home_yellow_cards",
    "away_yellow_cards",
    "home_goalkeeper_saves",
    "away_goalkeeper_saves",
    "home_passes",
    "away_passes",
    "home_passes_accurate",
    "away_passes_accurate",
)


@dataclass(frozen=True)
class RoutedField:
    value: object | None
    provider: str | None
    source_id: int | None = None


@dataclass
class RoutedMatchStatistics:
    match_id: int

    fields: dict[str, RoutedField] = field(
        default_factory=dict
    )

    def value(self, name):
        item = self.fields.get(name)

        return (
            item.value
            if item
            else None
        )

    def provider(self, name):
        item = self.fields.get(name)

        return (
            item.provider
            if item
            else None
        )

    @property
    def available_count(self):
        return sum(
            1
            for x in self.fields.values()
            if x.value is not None
        )

    @property
    def core_complete(self):
        return all(
            self.value(name) is not None
            for name in CORE_FIELDS
        )

    @property
    def providers_used(self):
        return {
            x.provider
            for x in self.fields.values()
            if x.provider
        }


class MatchStatisticsRouter:
    """
    Provider Feature Router v1.

    Field-level priority:

        API-Football normalized value
            ↓ missing
        GOAL normalized value
            ↓ missing / rejected by normalizer
        NULL

    GOAL raw conflicts never reach this layer unless explicitly
    resolved by a versioned GOAL normalizer rule.

    Historical feature builders should use bulk_route(), not route(),
    to avoid N+1 database access.
    """

    VERSION = "provider_feature_router_v1"

    def __init__(self):
        self.goal_provider = (
            Provider.objects.get(
                slug="goal_api"
            )
        )

    @staticmethod
    def _unique_match_ids(
        match_ids,
    ):
        result = []
        seen = set()

        for value in match_ids:
            mid = int(value)

            if mid in seen:
                continue

            seen.add(mid)
            result.append(mid)

        return result

    def _route_rows(
        self,
        match_id,
        *,
        api_row,
        goal_row,
    ):
        goal_stats = (
            goal_row.stats
            if goal_row
            else {}
        ) or {}

        result = RoutedMatchStatistics(
            match_id=match_id
        )

        for name in STAT_FIELDS:
            api_value = (
                getattr(
                    api_row,
                    name,
                    None,
                )
                if api_row
                else None
            )

            if api_value is not None:
                result.fields[name] = (
                    RoutedField(
                        value=api_value,
                        provider=(
                            "api_football"
                        ),
                        source_id=(
                            api_row.id
                        ),
                    )
                )

                continue

            goal_value = goal_stats.get(
                name
            )

            if goal_value is not None:
                result.fields[name] = (
                    RoutedField(
                        value=goal_value,
                        provider="goal_api",
                        source_id=(
                            goal_row.id
                        ),
                    )
                )

                continue

            result.fields[name] = (
                RoutedField(
                    value=None,
                    provider=None,
                    source_id=None,
                )
            )

        return result

    def route(
        self,
        match_id,
        *,
        api_row=None,
        goal_row=None,
    ):
        """
        Single-match convenience path.

        Do not call repeatedly from training loops.
        """

        match_id = int(
            match_id
        )

        if api_row is None:
            api_row = (
                MatchStatistics.objects
                .filter(
                    match_id=match_id,
                    provider="api_football",
                )
                .first()
            )

        if goal_row is None:
            goal_row = (
                ProviderMatchStatisticsObservation.objects
                .filter(
                    provider=(
                        self.goal_provider
                    ),
                    match_id=match_id,
                )
                .select_related(
                    "snapshot"
                )
                .order_by(
                    "-snapshot__fetched_at",
                    "-id",
                )
                .first()
            )

        return self._route_rows(
            match_id,
            api_row=api_row,
            goal_row=goal_row,
        )

    def iter_route(
        self,
        match_ids,
        *,
        chunk_size=2000,
    ):
        """
        Memory-bounded bulk router.

        Yields:
            (match_id, RoutedMatchStatistics)

        At most `chunk_size` routed matches are materialized
        at one time.

        Use this for large historical/training universes.
        """
        match_ids = self._unique_match_ids(
            match_ids
        )

        for start in range(
            0,
            len(match_ids),
            chunk_size,
        ):
            chunk = match_ids[
                start:start + chunk_size
            ]

            routed = self.bulk_route(
                chunk
            )

            for match_id in chunk:
                yield (
                    match_id,
                    routed[match_id],
                )

    def bulk_route(
        self,
        match_ids,
    ):
        """
        Resolve arbitrary many matches with two data queries:

        1. API-Football MatchStatistics.
        2. GOAL ProviderMatchStatisticsObservation.

        Provider lookup happens once in __init__.

        Returns:
            dict[int, RoutedMatchStatistics]
        """

        match_ids = (
            self._unique_match_ids(
                match_ids
            )
        )

        if not match_ids:
            return {}

        api_by_match = {
            row.match_id: row
            for row in (
                MatchStatistics.objects
                .filter(
                    match_id__in=match_ids,
                    provider="api_football",
                )
            )
        }

        goal_by_match = {}

        goal_rows = (
            ProviderMatchStatisticsObservation.objects
            .filter(
                provider=(
                    self.goal_provider
                ),
                match_id__in=match_ids,
            )
            .select_related(
                "snapshot"
            )
            .order_by(
                "match_id",
                "-snapshot__fetched_at",
                "-id",
            )
        )

        # Keep latest normalized observation
        # for each canonical match.
        for row in goal_rows:
            goal_by_match.setdefault(
                row.match_id,
                row,
            )

        result = {}

        for match_id in match_ids:
            result[match_id] = (
                self._route_rows(
                    match_id,
                    api_row=(
                        api_by_match.get(
                            match_id
                        )
                    ),
                    goal_row=(
                        goal_by_match.get(
                            match_id
                        )
                    ),
                )
            )

        return result
