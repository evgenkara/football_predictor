from football.models import Match

from data_collector.sofascore.client import SofaScoreClient
from football.services.collector import HistoricalCollector


class SeasonHistoryCollector:

    def __init__(self, client=None):
        self.client = client or SofaScoreClient()

        self.collector = HistoricalCollector(
            client=self.client
        )

    def collect_season(
        self,
        tournament_id: int,
        season_id: int,
        max_pages: int | None = None,
    ):
        """
        Collect all finished events for a tournament season.

        Example:

            /unique-tournament/36/season/77559/
            events/last/0
        """

        pages = 0
        discovered = 0
        existing = 0
        collected = 0
        failed = 0

        seen_events = set()

        page = 0

        while True:

            if (
                max_pages is not None
                and page >= max_pages
            ):
                break

            print(
                f"[SEASON] "
                f"Tournament {tournament_id}, "
                f"Season {season_id}, "
                f"page {page}"
            )

            try:

                data = (
                    self.client
                    .get_tournament_season_last_events(
                        tournament_id=tournament_id,
                        season_id=season_id,
                        page=page,
                    )
                )

            except Exception as exc:

                print(
                    f"[ERROR] "
                    f"Tournament {tournament_id}, "
                    f"season {season_id}, "
                    f"page {page}: {exc}"
                )

                failed += 1

                page += 1
                continue

            events = data.get(
                "events",
                []
            )

            if not events:

                print(
                    f"[STOP] No events "
                    f"on page {page}"
                )

                break

            pages += 1

            for event in events:

                event_id = event.get("id")

                if not event_id:
                    continue

                if event_id in seen_events:
                    continue

                seen_events.add(event_id)

                discovered += 1

                # -----------------------------------------
                # Check database
                # -----------------------------------------

                match = (
                    Match.objects
                    .filter(
                        sofascore_id=event_id
                    )
                    .first()
                )

                if match:

                    existing_types = set(
                        match.raw_data_items.values_list(
                            "data_type",
                            flat=True,
                        )
                    )

                    if (
                        self.collector.REQUIRED_DATA_TYPES
                        .issubset(existing_types)
                    ):

                        existing += 1

                        print(
                            f"[SKIP] Event "
                            f"{event_id}"
                        )

                        continue

                # -----------------------------------------
                # Collect event
                # -----------------------------------------

                try:

                    self.collector.collect_event(
                        event_id=event_id
                    )

                    collected += 1

                    print(
                        f"[OK] Event "
                        f"{event_id}"
                    )

                except Exception as exc:

                    failed += 1

                    print(
                        f"[FAILED] Event "
                        f"{event_id}: {exc}"
                    )

            # ---------------------------------------------
            # Pagination
            # ---------------------------------------------

            if not data.get(
                "hasNextPage",
                False,
            ):

                print(
                    "[STOP] No next page"
                )

                break

            page += 1

        return {
            "pages": pages,
            "discovered": discovered,
            "existing": existing,
            "collected": collected,
            "failed": failed,
            "requests": self.client.request_count,
        }