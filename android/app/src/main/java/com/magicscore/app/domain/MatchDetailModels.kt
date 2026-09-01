package com.magicscore.app.domain

import java.time.Instant

data class StatPair<T>(val home: T?, val away: T?)

data class MatchStatistics(
    val expectedGoals: StatPair<Double>,
    val shots: ShotStatistics,
    val possession: StatPair<Double>,
    val corners: StatPair<Int>,
    val offsides: StatPair<Int>,
    val fouls: StatPair<Int>,
    val cards: CardStatistics,
    val goalkeeping: GoalkeepingStatistics,
    val passing: PassingStatistics,
)

data class ShotStatistics(
    val total: StatPair<Int>,
    val onTarget: StatPair<Int>,
    val offTarget: StatPair<Int>,
    val blocked: StatPair<Int>,
    val insideBox: StatPair<Int>,
    val outsideBox: StatPair<Int>,
)

data class CardStatistics(val yellow: StatPair<Int>, val red: StatPair<Int>)

data class GoalkeepingStatistics(
    val saves: StatPair<Int>,
    val goalsPrevented: StatPair<Double>,
)

data class PassingStatistics(
    val total: StatPair<Int>,
    val accurate: StatPair<Int>,
    val accuracyPercent: StatPair<Double>,
)

sealed interface StatisticsAvailability {
    data class Available(val statistics: MatchStatistics) : StatisticsAvailability
    data object Unavailable : StatisticsAvailability
}

data class OfficialPrediction(
    val generatedAt: Instant,
    val matchResult: MatchResultProbabilities?,
    val totalGoals: Map<String, OverUnderProbabilities>?,
    val bothTeamsToScore: YesNoProbabilities?,
    val teamTotals: TeamTotalProbabilities?,
)

data class MatchResultProbabilities(val home: Double, val draw: Double, val away: Double)

data class OverUnderProbabilities(val over: Double, val under: Double)

data class YesNoProbabilities(val yes: Double, val no: Double)

data class TeamTotalProbabilities(
    val home: Map<String, OverUnderProbabilities>?,
    val away: Map<String, OverUnderProbabilities>?,
)

sealed interface PredictionAvailability {
    data class Available(val prediction: OfficialPrediction) : PredictionAvailability
    data object Unavailable : PredictionAvailability
}
