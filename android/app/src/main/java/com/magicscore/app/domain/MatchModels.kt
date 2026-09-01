package com.magicscore.app.domain

import java.time.Instant

data class MatchSummary(
    val id: Long,
    val kickoff: Instant,
    val status: MatchStatus,
    val homeTeam: TeamSummary,
    val awayTeam: TeamSummary,
    val tournament: TournamentSummary,
    val season: SeasonSummary,
    val score: MatchScore,
)

data class TeamSummary(
    val id: Long,
    val name: String,
    val shortName: String?,
)

data class TournamentSummary(
    val id: Long,
    val name: String,
    val countryCode: String?,
)

data class SeasonSummary(
    val id: Long,
    val name: String,
)

data class MatchScore(
    val home: Int?,
    val away: Int?,
) {
    val isComplete: Boolean
        get() = home != null && away != null
}

enum class MatchStatus(
    val publicValue: String,
    val label: String,
    val compactLabel: String,
) {
    Scheduled("scheduled", "Scheduled", "Scheduled"),
    Live("live", "LIVE", "LIVE"),
    Finished("finished", "Finished", "FT"),
    Postponed("postponed", "Postponed", "Postponed"),
    Cancelled("cancelled", "Cancelled", "Cancelled"),
    Interrupted("interrupted", "Interrupted", "Interrupted"),
    Suspended("suspended", "Suspended", "Suspended"),
    Abandoned("abandoned", "Abandoned", "Abandoned"),
    Awarded("awarded", "Awarded", "Awarded"),
    Walkover("walkover", "Walkover", "Walkover"),
    Unknown("unknown", "Unknown", "Unknown"),
    ;

    companion object {
        fun fromPublicValue(value: String): MatchStatus =
            entries.firstOrNull { it.publicValue == value } ?: Unknown
    }
}

enum class BackendHealth {
    Checking,
    Online,
    Offline,
}

data class TournamentGroup(
    val tournament: TournamentSummary,
    val matches: List<MatchSummary>,
)
