package com.magicscore.app.data.remote

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class HealthDto(
    val status: String,
)

@Serializable
data class PaginatedMatchesDto(
    val count: Int,
    val next: String?,
    val previous: String?,
    val results: List<MatchDto>,
)

@Serializable
data class MatchDto(
    val id: Long,
    @SerialName("kickoff_at") val kickoffAt: String,
    val status: String,
    @SerialName("home_team") val homeTeam: TeamDto,
    @SerialName("away_team") val awayTeam: TeamDto,
    val tournament: TournamentDto,
    val season: SeasonDto,
    val score: ScoreDto,
)

@Serializable
data class TeamDto(
    val id: Long,
    val name: String,
    @SerialName("short_name") val shortName: String?,
)

@Serializable
data class TournamentDto(
    val id: Long,
    val name: String,
    @SerialName("country_code") val countryCode: String?,
)

@Serializable
data class SeasonDto(
    val id: Long,
    val name: String,
)

@Serializable
data class ScoreDto(
    val home: Int?,
    val away: Int?,
)
