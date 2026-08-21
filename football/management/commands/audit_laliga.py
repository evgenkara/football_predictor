from django.core.management.base import BaseCommand

from django.db.models import Count, Q

from football.models import (
    Match,
    RawMatchData,
    Team,
    Tournament,
)


class Command(BaseCommand):

    help = "Audit collected LaLiga dataset"

    def handle(self, *args, **options):

        # =====================================================
        # Tournament
        # =====================================================

        try:
            laliga = Tournament.objects.get(
                sofascore_id=36
            )
        except Tournament.DoesNotExist:
            self.stderr.write(
                self.style.ERROR(
                    "LaLiga tournament not found"
                )
            )
            return

        self.stdout.write("")
        self.stdout.write("=" * 70)
        self.stdout.write("LALIGA DATASET AUDIT")
        self.stdout.write("=" * 70)

        # =====================================================
        # Basic statistics
        # =====================================================

        matches = Match.objects.filter(
            tournament=laliga,
            status="finished",
        )

        self.stdout.write("")
        self.stdout.write("BASIC")
        self.stdout.write("-" * 70)

        self.stdout.write(
            f"Tournament: {laliga.name}"
        )

        self.stdout.write(
            f"SofaScore ID: {laliga.sofascore_id}"
        )

        self.stdout.write(
            f"Finished matches: {matches.count()}"
        )

        teams = Team.objects.filter(
            Q(home_matches__tournament=laliga)
            |
            Q(away_matches__tournament=laliga)
        ).distinct()

        self.stdout.write(
            f"Teams: {teams.count()}"
        )

        # =====================================================
        # Seasons
        # =====================================================

        self.stdout.write("")
        self.stdout.write("SEASONS")
        self.stdout.write("-" * 70)

        seasons = (
            matches
            .values(
                "season_id",
                "season__sofascore_id",
                "season__name",
            )
            .annotate(
                matches_count=Count("id")
            )
            .order_by(
                "season__name"
            )
        )

        for season in seasons:

            self.stdout.write(
                f"{season['season_id']} "
                f"| SofaScore "
                f"{season['season__sofascore_id']} "
                f"| {season['season__name']} "
                f"| {season['matches_count']} matches"
            )

        # =====================================================
        # Raw data coverage
        # =====================================================

        self.stdout.write("")
        self.stdout.write("RAW DATA COVERAGE")
        self.stdout.write("-" * 70)

        total = matches.count()

        data_types = [
            RawMatchData.DataType.EVENT,
            RawMatchData.DataType.STATISTICS,
            RawMatchData.DataType.LINEUPS,
            RawMatchData.DataType.INCIDENTS,
        ]

        for data_type in data_types:

            count = (
                RawMatchData.objects
                .filter(
                    match__in=matches,
                    data_type=data_type,
                )
                .values("match_id")
                .distinct()
                .count()
            )

            percentage = (
                count / total * 100
                if total
                else 0
            )

            self.stdout.write(
                f"{data_type:<15} "
                f"{count:>5} / {total:<5} "
                f"({percentage:>6.2f}%)"
            )

        # =====================================================
        # Missing statistics
        # =====================================================

        self.stdout.write("")
        self.stdout.write("MISSING STATISTICS")
        self.stdout.write("-" * 70)

        statistics_matches = (
            RawMatchData.objects
            .filter(
                match__in=matches,
                data_type=RawMatchData.DataType.STATISTICS,
            )
            .values_list(
                "match_id",
                flat=True,
            )
        )

        missing_statistics = (
            matches
            .exclude(
                id__in=statistics_matches
            )
            .select_related(
                "home_team",
                "away_team",
                "season",
            )
            .order_by(
                "start_timestamp"
            )
        )

        missing_count = missing_statistics.count()

        self.stdout.write(
            f"Missing: {missing_count}"
        )

        for match in missing_statistics[:20]:

            self.stdout.write(
                f"{match.start_timestamp} | "
                f"{match.home_team.name} - "
                f"{match.away_team.name} | "
                f"{match.sofascore_id}"
            )

        if missing_count > 20:
            self.stdout.write(
                f"... and "
                f"{missing_count - 20} more"
            )

        # =====================================================
        # Duplicates
        # =====================================================

        self.stdout.write("")
        self.stdout.write("DUPLICATES")
        self.stdout.write("-" * 70)

        duplicates = (
            Match.objects
            .values("sofascore_id")
            .annotate(
                count=Count("id")
            )
            .filter(
                count__gt=1
            )
        )

        duplicate_count = duplicates.count()

        self.stdout.write(
            f"Duplicate Match SofaScore IDs: "
            f"{duplicate_count}"
        )

        raw_duplicates = (
            RawMatchData.objects
            .values(
                "match_id",
                "data_type",
            )
            .annotate(
                count=Count("id")
            )
            .filter(
                count__gt=1
            )
        )

        self.stdout.write(
            f"Duplicate RawMatchData records: "
            f"{raw_duplicates.count()}"
        )

        # =====================================================
        # Team coverage
        # =====================================================

        self.stdout.write("")
        self.stdout.write("TEAM COVERAGE")
        self.stdout.write("-" * 70)

        team_stats = []

        for team in teams:

            home_count = matches.filter(
                home_team=team
            ).count()

            away_count = matches.filter(
                away_team=team
            ).count()

            total_count = (
                home_count + away_count
            )

            team_stats.append(
                (
                    team.name,
                    home_count,
                    away_count,
                    total_count,
                )
            )

        for row in sorted(
            team_stats,
            key=lambda x: x[0],
        ):

            self.stdout.write(
                f"{row[0]:<30} "
                f"home={row[1]:>3} "
                f"away={row[2]:>3} "
                f"total={row[3]:>3}"
            )

        # =====================================================
        # Final
        # =====================================================

        self.stdout.write("")
        self.stdout.write("=" * 70)
        self.stdout.write("AUDIT FINISHED")
        self.stdout.write("=" * 70)