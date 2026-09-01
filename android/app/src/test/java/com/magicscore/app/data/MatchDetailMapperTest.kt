package com.magicscore.app.data

import com.magicscore.app.data.remote.MatchPredictionResponseDto
import com.magicscore.app.data.remote.MatchStatisticsResponseDto
import com.magicscore.app.domain.OfficialPrediction
import com.magicscore.app.domain.PredictionAvailability
import com.magicscore.app.domain.StatisticsAvailability
import com.magicscore.app.matchStatisticsDto
import com.magicscore.app.predictionResponse
import com.magicscore.app.statisticsResponse
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class MatchDetailMapperTest {
    @Test
    fun `available statistics map exact public groups`() {
        val result = statisticsResponse().toDomain(1) as StatisticsAvailability.Available

        assertEquals(1.72, result.statistics.expectedGoals.home!!, 0.0)
        assertEquals(8, result.statistics.shots.total.away)
        assertEquals(86.2, result.statistics.passing.accuracyPercent.home!!, 0.0)
    }

    @Test
    fun `unavailable statistics remain a successful unavailable state`() {
        val result = statisticsResponse(available = false, statistics = null).toDomain(1)

        assertSame(StatisticsAvailability.Unavailable, result)
    }

    @Test
    fun `null statistic values remain null`() {
        val result = statisticsResponse(
            statistics = matchStatisticsDto(expectedHome = null, expectedAway = null),
        ).toDomain(1) as StatisticsAvailability.Available

        assertNull(result.statistics.expectedGoals.home)
        assertNull(result.statistics.expectedGoals.away)
    }

    @Test
    fun `unavailable prediction remains distinct`() {
        val result = predictionResponse(
            available = false,
            generatedAt = null,
            prediction = null,
        ).toDomain(1)

        assertSame(PredictionAvailability.Unavailable, result)
    }

    @Test
    fun `partial prediction maps only markets present and preserves decimals`() {
        val dto = predictionResponse().copy(
            prediction = predictionResponse().prediction!!.copy(
                markets = predictionResponse().prediction!!.markets.copy(
                    totalGoals = null,
                    bothTeamsToScore = null,
                    teamTotals = null,
                ),
            ),
        )

        val prediction = (dto.toDomain(1) as PredictionAvailability.Available).prediction

        assertEquals(0.523, prediction.matchResult!!.home, 0.0)
        assertNull(prediction.totalGoals)
        assertNull(prediction.bothTeamsToScore)
        assertNull(prediction.teamTotals)
    }

    @Test
    fun `probabilities remain decimal values in the domain`() {
        val prediction = (
            predictionResponse().toDomain(1) as PredictionAvailability.Available
            ).prediction

        assertEquals(0.523, prediction.matchResult!!.home, 0.0)
        assertEquals(0.61, prediction.totalGoals!!["2.5"]!!.over, 0.0)
        assertEquals(0.57, prediction.bothTeamsToScore!!.yes, 0.0)
        assertEquals(0.51, prediction.teamTotals!!.home!!["1.5"]!!.over, 0.0)
    }

    @Test
    fun `unknown additive JSON fields are tolerated`() {
        val json = Json { ignoreUnknownKeys = true; explicitNulls = true }
        val statistics = json.decodeFromString<MatchStatisticsResponseDto>(
            """{"match_id":1,"available":false,"statistics":null,"future_field":{"x":1}}""",
        )
        val prediction = json.decodeFromString<MatchPredictionResponseDto>(
            """{"match_id":1,"available":true,"generated_at":"2026-09-01T10:30:00Z","prediction":{"version":"predictions.v1","markets":{"match_result":{"home":0.5,"draw":0.3,"away":0.2},"future_market":{"value":0.8}},"artifact_hash":"private"},"provider_id":99}""",
        )

        assertSame(StatisticsAvailability.Unavailable, statistics.toDomain(1))
        assertEquals(
            0.5,
            (prediction.toDomain(1) as PredictionAvailability.Available).prediction.matchResult!!.home,
            0.0,
        )
    }

    @Test
    fun `prediction domain exposes no provider or internal metadata`() {
        val names = OfficialPrediction::class.java.declaredFields.map { it.name }.toSet()
        val forbiddenFragments = listOf(
            "provider", "model", "feature", "training", "dataset", "artifact", "revision", "confidence",
        )

        assertTrue(forbiddenFragments.none { fragment -> names.any { it.contains(fragment, ignoreCase = true) } })
        assertFalse(names.contains("markets"))
    }
}
