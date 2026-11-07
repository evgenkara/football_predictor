package com.magicscore.app.domain

import java.time.Instant

data class MatchSummary(
    val id: Long,
    val kickoff: Instant,
    val status: MatchStatus,
    val homeTeam: TeamSummary,
    val awayTeam: TeamSummary,
    val tournament: TournamentSummary,
    val score: MatchScore,
    val statusShort: String? = null,
    val statusMinute: Int? = null,
    val statusExtra: Int? = null,
)

data class TeamSummary(val id: Long, val name: String, val logo: String?)
data class TournamentSummary(
    val id: Long,
    val name: String,
    val country: String?,
    val countryCode: String?,
    val logo: String?,
    val apiFootballId: Int? = null,
)
data class MatchScore(val home: Int?, val away: Int?)

enum class MatchStatus(val publicValue: String) {
    Scheduled("scheduled"), Live("live"), Finished("finished"),
    Postponed("postponed"), Cancelled("cancelled"), Interrupted("interrupted"),
    Suspended("suspended"), Abandoned("abandoned"), Awarded("awarded"),
    Walkover("walkover"), Unknown("unknown");

    companion object {
        fun fromPublicValue(value: String) = entries.firstOrNull {
            it.publicValue == value.lowercase()
        } ?: Unknown
    }
}

data class TournamentGroup(
    val tournament: TournamentSummary,
    val matches: List<MatchSummary>,
)

enum class BackendHealth { Checking, Online, Offline }
