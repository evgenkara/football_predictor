package com.magicscore.app.data.remote

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class MatchStatisticsResponseDto(
    @SerialName("match_id") val matchId: Long,
    val available: Boolean,
    val statistics: MatchStatisticsDto?,
)

@Serializable
data class MatchStatisticsDto(
    @SerialName("expected_goals") val expectedGoals: DecimalPairDto,
    val shots: ShotsDto,
    val possession: DecimalPairDto,
    val corners: CountPairDto,
    val offsides: CountPairDto,
    val fouls: CountPairDto,
    val cards: CardsDto,
    val goalkeeping: GoalkeepingDto,
    val passing: PassingDto,
)

@Serializable
data class DecimalPairDto(val home: Double?, val away: Double?)

@Serializable
data class CountPairDto(val home: Int?, val away: Int?)

@Serializable
data class ShotsDto(
    val total: CountPairDto,
    @SerialName("on_target") val onTarget: CountPairDto,
    @SerialName("off_target") val offTarget: CountPairDto,
    val blocked: CountPairDto,
    @SerialName("inside_box") val insideBox: CountPairDto,
    @SerialName("outside_box") val outsideBox: CountPairDto,
)

@Serializable
data class CardsDto(
    val yellow: CountPairDto,
    val red: CountPairDto,
)

@Serializable
data class GoalkeepingDto(
    val saves: CountPairDto,
    @SerialName("goals_prevented") val goalsPrevented: DecimalPairDto,
)

@Serializable
data class PassingDto(
    val total: CountPairDto,
    val accurate: CountPairDto,
    @SerialName("accuracy_percent") val accuracyPercent: DecimalPairDto,
)

@Serializable
data class MatchPredictionResponseDto(
    @SerialName("match_id") val matchId: Long,
    val available: Boolean,
    @SerialName("generated_at") val generatedAt: String? = null,
    val prediction: PredictionDto?,
)

@Serializable
data class PredictionDto(
    val version: String,
    val markets: PredictionMarketsDto,
)

@Serializable
data class PredictionMarketsDto(
    @SerialName("match_result") val matchResult: MatchResultMarketDto? = null,
    @SerialName("total_goals") val totalGoals: Map<String, OverUnderDto>? = null,
    @SerialName("both_teams_to_score") val bothTeamsToScore: YesNoDto? = null,
    @SerialName("team_totals") val teamTotals: TeamTotalsDto? = null,
)

@Serializable
data class MatchResultMarketDto(
    val home: Double,
    val draw: Double,
    val away: Double,
)

@Serializable
data class OverUnderDto(
    val over: Double,
    val under: Double,
)

@Serializable
data class YesNoDto(
    val yes: Double,
    val no: Double,
)

@Serializable
data class TeamTotalsDto(
    val home: Map<String, OverUnderDto>? = null,
    val away: Map<String, OverUnderDto>? = null,
)
