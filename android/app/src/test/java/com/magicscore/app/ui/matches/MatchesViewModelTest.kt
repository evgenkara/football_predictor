package com.magicscore.app.ui.matches

import com.magicscore.app.data.MatchesRepository
import com.magicscore.app.domain.BackendHealth
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.matchSummary
import java.io.IOException
import java.time.Clock
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset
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
class MatchesViewModelTest {
    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    private val today = LocalDate.of(2026, 9, 1)
    private val clock = Clock.fixed(Instant.parse("2026-09-01T12:00:00Z"), ZoneOffset.UTC)

    @Test
    fun `initial state is loading for UTC today`() = runTest(mainDispatcherRule.dispatcher) {
        val viewModel = MatchesViewModel(FakeRepository(), clock)

        assertEquals(today, viewModel.uiState.value.selectedDate)
        assertSame(MatchesContentState.Loading, viewModel.uiState.value.content)
        assertEquals(BackendHealth.Checking, viewModel.uiState.value.backendHealth)
    }

    @Test
    fun `successful initial load becomes grouped ready state`() = runTest(mainDispatcherRule.dispatcher) {
        val viewModel = MatchesViewModel(
            FakeRepository(matches = listOf(matchSummary(id = 4))),
            clock,
        )

        runCurrent()

        val content = viewModel.uiState.value.content as MatchesContentState.Ready
        assertEquals(listOf(4L), content.groups.single().matches.map { it.id })
        assertEquals(BackendHealth.Online, viewModel.uiState.value.backendHealth)
    }

    @Test
    fun `successful empty response becomes empty state`() = runTest(mainDispatcherRule.dispatcher) {
        val viewModel = MatchesViewModel(FakeRepository(matches = emptyList()), clock)

        runCurrent()

        assertSame(MatchesContentState.Empty, viewModel.uiState.value.content)
    }

    @Test
    fun `match failure becomes safe error state`() = runTest(mainDispatcherRule.dispatcher) {
        val viewModel = MatchesViewModel(FakeRepository(matchFailure = IOException("offline")), clock)

        runCurrent()

        assertSame(MatchesContentState.Error, viewModel.uiState.value.content)
    }

    @Test
    fun `retry starts a new load and can recover`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository(matchFailure = IOException("offline"))
        val viewModel = MatchesViewModel(repository, clock)
        runCurrent()
        repository.matchFailure = null
        repository.matches = listOf(matchSummary(id = 8))

        viewModel.retry()
        assertSame(MatchesContentState.Loading, viewModel.uiState.value.content)
        runCurrent()

        assertTrue(viewModel.uiState.value.content is MatchesContentState.Ready)
        assertEquals(listOf(today, today), repository.requestedDates)
    }

    @Test
    fun `previous day updates selection and loads it`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository()
        val viewModel = MatchesViewModel(repository, clock)
        runCurrent()

        viewModel.previousDay()
        runCurrent()

        assertEquals(today.minusDays(1), viewModel.uiState.value.selectedDate)
        assertEquals(today.minusDays(1), repository.requestedDates.last())
    }

    @Test
    fun `next day updates selection and loads it`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository()
        val viewModel = MatchesViewModel(repository, clock)
        runCurrent()

        viewModel.nextDay()
        runCurrent()

        assertEquals(today.plusDays(1), viewModel.uiState.value.selectedDate)
        assertEquals(today.plusDays(1), repository.requestedDates.last())
    }

    @Test
    fun `today returns selection to current UTC day`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = FakeRepository()
        val viewModel = MatchesViewModel(repository, clock)
        runCurrent()
        viewModel.nextDay()
        runCurrent()

        viewModel.today()
        runCurrent()

        assertEquals(today, viewModel.uiState.value.selectedDate)
        assertEquals(today, repository.requestedDates.last())
    }

    @Test
    fun `late cancelled request cannot overwrite a newer selected date`() =
        runTest(mainDispatcherRule.dispatcher) {
            val firstResult = CompletableDeferred<List<MatchSummary>>()
            val secondResult = CompletableDeferred<List<MatchSummary>>()
            val repository = object : MatchesRepository {
                override suspend fun getMatchesForDate(date: LocalDate): List<MatchSummary> =
                    withContext(NonCancellable) {
                        if (date == today) firstResult.await() else secondResult.await()
                    }

                override suspend fun checkHealth(): BackendHealth = BackendHealth.Online
            }
            val viewModel = MatchesViewModel(repository, clock)
            runCurrent()

            viewModel.nextDay()
            runCurrent()
            secondResult.complete(listOf(matchSummary(id = 2)))
            runCurrent()
            firstResult.complete(listOf(matchSummary(id = 1)))
            runCurrent()

            assertEquals(today.plusDays(1), viewModel.uiState.value.selectedDate)
            val content = viewModel.uiState.value.content as MatchesContentState.Ready
            assertEquals(listOf(2L), content.groups.single().matches.map { it.id })
        }

    @Test
    fun `health failure does not prevent successful matches`() = runTest(mainDispatcherRule.dispatcher) {
        val viewModel = MatchesViewModel(
            FakeRepository(
                matches = listOf(matchSummary(id = 5)),
                healthFailure = IOException("offline"),
            ),
            clock,
        )

        runCurrent()

        assertEquals(BackendHealth.Offline, viewModel.uiState.value.backendHealth)
        assertTrue(viewModel.uiState.value.content is MatchesContentState.Ready)
    }

    private class FakeRepository(
        var matches: List<MatchSummary> = emptyList(),
        var matchFailure: Exception? = null,
        private val health: BackendHealth = BackendHealth.Online,
        private val healthFailure: Exception? = null,
    ) : MatchesRepository {
        val requestedDates = mutableListOf<LocalDate>()

        override suspend fun getMatchesForDate(date: LocalDate): List<MatchSummary> {
            requestedDates += date
            matchFailure?.let { throw it }
            return matches
        }

        override suspend fun checkHealth(): BackendHealth {
            healthFailure?.let { throw it }
            return health
        }
    }
}
