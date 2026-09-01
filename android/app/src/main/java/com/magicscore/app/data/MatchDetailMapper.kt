package com.magicscore.app.data

import com.magicscore.app.data.remote.CountPairDto
import com.magicscore.app.data.remote.DecimalPairDto
import com.magicscore.app.data.remote.MatchPredictionResponseDto
import com.magicscore.app.data.remote.MatchStatisticsResponseDto
import com.magicscore.app.data.remote.OverUnderDto
import com.magicscore.app.domain.CardStatistics
import com.magicscore.app.domain.GoalkeepingStatistics
import com.magicscore.app.domain.MatchResultProbabilities
import com.magicscore.app.domain.MatchStatistics
import com.magicscore.app.domain.OfficialPrediction
import com.magicscore.app.domain.OverUnderProbabilities
import com.magicscore.app.domain.PassingStatistics
import com.magicscore.app.domain.PredictionAvailability
import com.magicscore.app.domain.ShotStatistics
import com.magicscore.app.domain.StatPair
import com.magicscore.app.domain.StatisticsAvailability
import com.magicscore.app.domain.TeamTotalProbabilities
import com.magicscore.app.domain.YesNoProbabilities
import java.time.OffsetDateTime
import java.time.format.DateTimeFormatter
import kotlin.math.abs

internal fun MatchStatisticsResponseDto.toDomain(expectedMatchId: Long): StatisticsAvailability {
    require(matchId == expectedMatchId) { "Statistics response match ID does not match the request." }
    if (!available) {
        require(statistics == null) { "Unavailable statistics must be null." }
        return StatisticsAvailability.Unavailable
    }
    val value = requireNotNull(statistics) { "Available statistics must be present." }
    return StatisticsAvailability.Available(
        MatchStatistics(
            expectedGoals = value.expectedGoals.toDomain(),
            shots = ShotStatistics(
                total = value.shots.total.toDomain(),
                onTarget = value.shots.onTarget.toDomain(),
                offTarget = value.shots.offTarget.toDomain(),
                blocked = value.shots.blocked.toDomain(),
                insideBox = value.shots.insideBox.toDomain(),
                outsideBox = value.shots.outsideBox.toDomain(),
            ),
            possession = value.possession.toDomain(),
            corners = value.corners.toDomain(),
            offsides = value.offsides.toDomain(),
            fouls = value.fouls.toDomain(),
            cards = CardStatistics(value.cards.yellow.toDomain(), value.cards.red.toDomain()),
            goalkeeping = GoalkeepingStatistics(
                saves = value.goalkeeping.saves.toDomain(),
                goalsPrevented = value.goalkeeping.goalsPrevented.toDomain(),
            ),
            passing = PassingStatistics(
                total = value.passing.total.toDomain(),
                accurate = value.passing.accurate.toDomain(),
                accuracyPercent = value.passing.accuracyPercent.toDomain(),
            ),
        ),
    )
}

internal fun MatchPredictionResponseDto.toDomain(expectedMatchId: Long): PredictionAvailability {
    require(matchId == expectedMatchId) { "Prediction response match ID does not match the request." }
    if (!available) {
        require(prediction == null && generatedAt == null) {
            "Unavailable prediction must not include prediction data."
        }
        return PredictionAvailability.Unavailable
    }
    val value = requireNotNull(prediction) { "Available prediction must be present." }
    require(value.version == PUBLIC_PREDICTION_VERSION) { "Unsupported prediction version." }
    val generated = OffsetDateTime.parse(
        requireNotNull(generatedAt) { "Available prediction must include generated_at." },
        DateTimeFormatter.ISO_OFFSET_DATE_TIME,
    ).toInstant()
    value.markets.totalGoals?.keys?.forEach(::validateLine)
    value.markets.teamTotals?.home?.keys?.forEach(::validateLine)
    value.markets.teamTotals?.away?.keys?.forEach(::validateLine)
    value.markets.matchResult?.let { validateProbabilities(it.home, it.draw, it.away) }
    value.markets.totalGoals?.values?.forEach { validateProbabilities(it.over, it.under) }
    value.markets.bothTeamsToScore?.let { validateProbabilities(it.yes, it.no) }
    value.markets.teamTotals?.home?.values?.forEach { validateProbabilities(it.over, it.under) }
    value.markets.teamTotals?.away?.values?.forEach { validateProbabilities(it.over, it.under) }

    return PredictionAvailability.Available(
        OfficialPrediction(
            generatedAt = generated,
            matchResult = value.markets.matchResult?.let {
                MatchResultProbabilities(it.home, it.draw, it.away)
            },
            totalGoals = value.markets.totalGoals?.mapValues { it.value.toDomain() },
            bothTeamsToScore = value.markets.bothTeamsToScore?.let {
                YesNoProbabilities(it.yes, it.no)
            },
            teamTotals = value.markets.teamTotals?.let { totals ->
                TeamTotalProbabilities(
                    home = totals.home?.mapValues { it.value.toDomain() },
                    away = totals.away?.mapValues { it.value.toDomain() },
                )
            },
        ),
    )
}

private fun CountPairDto.toDomain() = StatPair(home, away)

private fun DecimalPairDto.toDomain() = StatPair(home, away)

private fun OverUnderDto.toDomain() = OverUnderProbabilities(over, under)

private fun validateProbabilities(vararg values: Double) {
    require(values.all { it.isFinite() && it in 0.0..1.0 }) {
        "Prediction probabilities must be finite decimals between zero and one."
    }
    require(abs(values.sum() - 1.0) <= PROBABILITY_TOLERANCE) {
        "Prediction probability groups must sum to one."
    }
}

private fun validateLine(line: String) {
    require(CANONICAL_HALF_GOAL_LINE.matches(line)) {
        "Prediction lines must use canonical non-negative half-goal text."
    }
}

private const val PUBLIC_PREDICTION_VERSION = "predictions.v1"
private const val PROBABILITY_TOLERANCE = 1e-6
private val CANONICAL_HALF_GOAL_LINE = Regex("(?:0|[1-9][0-9]*)\\.5")
