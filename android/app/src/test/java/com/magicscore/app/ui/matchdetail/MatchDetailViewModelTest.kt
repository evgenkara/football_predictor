package com.magicscore.app.ui.matchdetail

import androidx.lifecycle.SavedStateHandle
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.data.MatchLookupResult
import com.magicscore.app.data.toDomain
import com.magicscore.app.domain.PredictionAvailability
import com.magicscore.app.domain.StatisticsAvailability
import com.magicscore.app.matchSummary
import com.magicscore.app.predictionResponse
import com.magicscore.app.statisticsResponse
import com.magicscore.app.ui.matches.MainDispatcherRule
import java.io.IOException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class MatchDetailViewModelTest {
    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    private val availableStatistics = statisticsResponse().toDomain(1)
    private val availablePrediction = predictionResponse().toDomain(1)

    @Test
    fun `initial valid route is loading`() = runTest(mainDispatcherRule.dispatcher) {
        val viewModel = viewModel(FakeRepository())

        assertSame(PrimaryMatchState.Loading, viewModel.uiState.value.primary)
        assertSame(StatisticsSectionState.Loading, viewModel.uiState.value.statistics)
        assertSame(PredictionSectionState.Loading, viewModel.uiState.value.prediction)
    }

    @Test
    fun `primary is ready before secondary completion`() = runTest(mainDispatcherRule.dispatcher) {
        val statistics = CompletableDeferred<StatisticsAvailability>()
        val prediction = CompletableDeferred<PredictionAvailability>()
        val repository = FakeRepository().apply {
            statisticsHandler = { statistics.await() }
            predictionHandler = { prediction.await() }
        }

        val viewModel = viewModel(repository)
        runCurrent()

        assertTrue(viewModel.uiState.value.primary is PrimaryMatchState.Ready)
        assertSame(StatisticsSectionState.Loading, viewModel.uiState.value.statistics)
        assertSame(PredictionSectionState.Loading, viewModel.uiState.value.prediction)
    }

    @Test
    fun `statistics and prediction complete independently`() = runTest(mainDispatcherRule.dispatcher) {
        val statistics = CompletableDeferred<StatisticsAvailability>()
        val prediction = CompletableDeferred<PredictionAvailability>()
        val repository = FakeRepository().apply {
            statisticsHandler = { statistics.await() }
            predictionHandler = { prediction.await() }
        }
        val viewModel = viewModel(repository)
        runCurrent()

        statistics.complete(availableStatistics)
        runCurrent()
        assertTrue(viewModel.uiState.value.statistics is StatisticsSectionState.Available)
        assertSame(PredictionSectionState.Loading, viewModel.uiState.value.prediction)

        prediction.complete(availablePrediction)
        runCurrent()
        assertTrue(viewModel.uiState.value.prediction is PredictionSectionState.Available)
    }

    @Test
    fun `statistics failure does not hide prediction`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository().apply {
            statisticsHandler = { throw IOException("statistics offline") }
        }

        val viewModel = viewModel(repository)
        runCurrent()

        assertSame(StatisticsSectionState.Error, viewModel.uiState.value.statistics)
        assertTrue(viewModel.uiState.value.prediction is PredictionSectionState.Available)
        assertTrue(viewModel.uiState.value.primary is PrimaryMatchState.Ready)
    }

    @Test
    fun `prediction failure does not hide statistics`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository().apply {
            predictionHandler = { throw IOException("prediction offline") }
        }

        val viewModel = viewModel(repository)
        runCurrent()

        assertSame(PredictionSectionState.Error, viewModel.uiState.value.prediction)
        assertTrue(viewModel.uiState.value.statistics is StatisticsSectionState.Available)
    }

    @Test
    fun `prediction unavailable is distinct from error`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository().apply {
            predictionHandler = { PredictionAvailability.Unavailable }
        }

        val viewModel = viewModel(repository)
        runCurrent()

        assertSame(PredictionSectionState.Unavailable, viewModel.uiState.value.prediction)
    }

    @Test
    fun `statistics unavailable is distinct from error`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository().apply {
            statisticsHandler = { StatisticsAvailability.Unavailable }
        }

        val viewModel = viewModel(repository)
        runCurrent()

        assertSame(StatisticsSectionState.Unavailable, viewModel.uiState.value.statistics)
    }

    @Test
    fun `primary not found never starts secondary requests`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository().apply {
            matchHandler = { MatchLookupResult.NotFound }
        }

        val viewModel = viewModel(repository)
        runCurrent()

        assertSame(PrimaryMatchState.NotFound, viewModel.uiState.value.primary)
        assertEquals(0, repository.statisticsCalls)
        assertEquals(0, repository.predictionCalls)
    }

    @Test
    fun `primary retry can recover`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository()
        repository.matchHandler = { throw IOException("offline") }
        val viewModel = viewModel(repository)
        runCurrent()
        assertSame(PrimaryMatchState.Error, viewModel.uiState.value.primary)
        repository.matchHandler = { MatchLookupResult.Found(matchSummary()) }

        viewModel.retryPrimary()
        assertSame(PrimaryMatchState.Loading, viewModel.uiState.value.primary)
        runCurrent()

        assertTrue(viewModel.uiState.value.primary is PrimaryMatchState.Ready)
        assertEquals(2, repository.matchCalls)
    }

    @Test
    fun `statistics retry is section scoped`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository().apply {
            statisticsHandler = { throw IOException("offline") }
        }
        val viewModel = viewModel(repository)
        runCurrent()
        repository.statisticsHandler = { availableStatistics }

        viewModel.retryStatistics()
        assertSame(StatisticsSectionState.Loading, viewModel.uiState.value.statistics)
        runCurrent()

        assertTrue(viewModel.uiState.value.statistics is StatisticsSectionState.Available)
        assertEquals(2, repository.statisticsCalls)
        assertEquals(1, repository.predictionCalls)
    }

    @Test
    fun `prediction retry is section scoped`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository().apply {
            predictionHandler = { throw IOException("offline") }
        }
        val viewModel = viewModel(repository)
        runCurrent()
        repository.predictionHandler = { availablePrediction }

        viewModel.retryPrediction()
        assertSame(PredictionSectionState.Loading, viewModel.uiState.value.prediction)
        runCurrent()

        assertTrue(viewModel.uiState.value.prediction is PredictionSectionState.Available)
        assertEquals(2, repository.predictionCalls)
        assertEquals(1, repository.statisticsCalls)
    }

    @Test
    fun `late stale primary retry cannot overwrite newer match`() = runTest(mainDispatcherRule.dispatcher) {
        val first = CompletableDeferred<MatchLookupResult>()
        val second = CompletableDeferred<MatchLookupResult>()
        val repository = FakeRepository().apply {
            matchHandler = {
                if (matchCalls == 1) {
                    withContext(NonCancellable) { first.await() }
                } else {
                    second.await()
                }
            }
        }
        val viewModel = viewModel(repository)
        runCurrent()

        viewModel.retryPrimary()
        runCurrent()
        second.complete(MatchLookupResult.Found(matchSummary(id = 2)))
        runCurrent()
        first.complete(MatchLookupResult.Found(matchSummary(id = 1)))
        runCurrent()

        val ready = viewModel.uiState.value.primary as PrimaryMatchState.Ready
        assertEquals(2, ready.match.id)
    }

    @Test
    fun `invalid route ID is controlled and makes no request`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository()
        val viewModel = MatchDetailViewModel(SavedStateHandle(mapOf("id" to "provider-42")), repository)
        runCurrent()

        assertSame(PrimaryMatchState.InvalidId, viewModel.uiState.value.primary)
        assertEquals(0, repository.matchCalls)
    }

    private fun viewModel(repository: MatchDetailRepository) = MatchDetailViewModel(
        SavedStateHandle(mapOf("id" to "1")),
        repository,
    )

    private inner class FakeRepository : MatchDetailRepository {
        var matchCalls = 0
        var statisticsCalls = 0
        var predictionCalls = 0
        var matchHandler: suspend (Long) -> MatchLookupResult = {
            MatchLookupResult.Found(matchSummary())
        }
        var statisticsHandler: suspend (Long) -> StatisticsAvailability = { availableStatistics }
        var predictionHandler: suspend (Long) -> PredictionAvailability = { availablePrediction }

        override suspend fun getMatch(id: Long): MatchLookupResult {
            matchCalls += 1
            return matchHandler(id)
        }

        override suspend fun getStatistics(id: Long): StatisticsAvailability {
            statisticsCalls += 1
            return statisticsHandler(id)
        }

        override suspend fun getPrediction(id: Long): PredictionAvailability {
            predictionCalls += 1
            return predictionHandler(id)
        }
    }
}
