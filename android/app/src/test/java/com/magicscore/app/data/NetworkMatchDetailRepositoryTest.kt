package com.magicscore.app.data

import com.magicscore.app.data.remote.HealthDto
import com.magicscore.app.data.remote.MagicscoreApi
import com.magicscore.app.data.remote.MatchDto
import com.magicscore.app.data.remote.MatchPredictionResponseDto
import com.magicscore.app.data.remote.MatchStatisticsResponseDto
import com.magicscore.app.data.remote.PaginatedMatchesDto
import com.magicscore.app.domain.PredictionAvailability
import com.magicscore.app.domain.StatisticsAvailability
import com.magicscore.app.matchDto
import com.magicscore.app.predictionResponse
import com.magicscore.app.statisticsResponse
import java.io.IOException
import kotlinx.coroutines.test.runTest
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertThrows
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

class NetworkMatchDetailRepositoryTest {
    @Test
    fun `primary success returns canonical mapped match`() = runTest {
        val result = NetworkMatchDetailRepository(FakeApi()).getMatch(1) as MatchLookupResult.Found

        assertEquals(1, result.match.id)
        assertEquals("Alpha FC", result.match.homeTeam.name)
    }

    @Test
    fun `primary 404 is distinguished from request failure`() = runTest {
        val result = NetworkMatchDetailRepository(FakeApi(matchFailure = httpFailure(404))).getMatch(1)

        assertSame(MatchLookupResult.NotFound, result)
    }

    @Test
    fun `primary non-404 error is translated`() {
        val repository = NetworkMatchDetailRepository(FakeApi(matchFailure = IOException("offline")))

        assertThrows(MatchDetailRepositoryException.Connectivity::class.java) {
            runTest { repository.getMatch(1) }
        }
    }

    @Test
    fun `statistics available maps through repository`() = runTest {
        val result = NetworkMatchDetailRepository(FakeApi()).getStatistics(1)

        assertEquals(15, (result as StatisticsAvailability.Available).statistics.shots.total.home)
    }

    @Test
    fun `statistics unavailable remains unavailable`() = runTest {
        val api = FakeApi(statistics = statisticsResponse(available = false, statistics = null))

        assertSame(StatisticsAvailability.Unavailable, NetworkMatchDetailRepository(api).getStatistics(1))
    }

    @Test
    fun `statistics error is translated independently`() {
        val repository = NetworkMatchDetailRepository(FakeApi(statisticsFailure = IOException("offline")))

        assertThrows(MatchDetailRepositoryException.Connectivity::class.java) {
            runTest { repository.getStatistics(1) }
        }
    }

    @Test
    fun `prediction available maps through repository`() = runTest {
        val result = NetworkMatchDetailRepository(FakeApi()).getPrediction(1)

        assertEquals(0.523, (result as PredictionAvailability.Available).prediction.matchResult!!.home, 0.0)
    }

    @Test
    fun `prediction unavailable remains unavailable`() = runTest {
        val api = FakeApi(
            prediction = predictionResponse(available = false, generatedAt = null, prediction = null),
        )

        assertSame(PredictionAvailability.Unavailable, NetworkMatchDetailRepository(api).getPrediction(1))
    }

    @Test
    fun `prediction error is translated independently`() {
        val repository = NetworkMatchDetailRepository(FakeApi(predictionFailure = IOException("offline")))

        assertThrows(MatchDetailRepositoryException.Connectivity::class.java) {
            runTest { repository.getPrediction(1) }
        }
    }

    private class FakeApi(
        private val match: MatchDto = matchDto(),
        private val statistics: MatchStatisticsResponseDto = statisticsResponse(),
        private val prediction: MatchPredictionResponseDto = predictionResponse(),
        private val matchFailure: Throwable? = null,
        private val statisticsFailure: Throwable? = null,
        private val predictionFailure: Throwable? = null,
    ) : MagicscoreApi {
        override suspend fun getHealth(): HealthDto = error("Not used")
        override suspend fun getMatches(date: String, page: Int, pageSize: Int): PaginatedMatchesDto = error("Not used")
        override suspend fun getMatch(id: Long): MatchDto = matchFailure?.let { throw it } ?: match
        override suspend fun getMatchStatistics(id: Long): MatchStatisticsResponseDto =
            statisticsFailure?.let { throw it } ?: statistics
        override suspend fun getMatchPredictions(id: Long): MatchPredictionResponseDto =
            predictionFailure?.let { throw it } ?: prediction
    }

    companion object {
        private fun httpFailure(code: Int): HttpException = HttpException(
            Response.error<Any>(code, "error".toResponseBody()),
        )
    }
}
