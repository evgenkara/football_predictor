package com.magicscore.app.ui.matches

import com.magicscore.app.data.MatchesRepository
import com.magicscore.app.domain.TournamentGroup
import com.magicscore.app.ui.MainDispatcherRule
import java.time.Clock
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class LiveMatchesViewModelTest {
    @get:Rule val mainDispatcherRule = MainDispatcherRule()
    private val clock = Clock.fixed(Instant.parse("2026-11-07T10:00:00Z"), ZoneOffset.UTC)

    @Test fun `calendar date selection cannot change LIVE date`() = runTest(mainDispatcherRule.dispatcher) {
        val calendarRepository = RecordingRepository()
        val calendar = MatchesViewModel(calendarRepository, clock)
        runCurrent()
        calendar.previousDay()
        runCurrent()

        val liveRepository = RecordingRepository()
        val live = LiveMatchesViewModel(liveRepository, clock, pollIntervalMillis = 1_000)
        live.startUpdates()
        runCurrent()

        assertEquals(LocalDate.of(2026, 11, 6), calendar.uiState.value.selectedDate)
        assertEquals(LocalDate.of(2026, 11, 7), live.uiState.value.selectedDate)
        assertEquals(listOf(LocalDate.of(2026, 11, 7)), liveRepository.requests)
        live.stopUpdates()
    }

    @Test fun `visible LIVE polls even when previous response has no live match and stops when hidden`() =
        runTest(mainDispatcherRule.dispatcher) {
            val repository = RecordingRepository()
            val live = LiveMatchesViewModel(repository, clock, pollIntervalMillis = 1_000)

            live.startUpdates()
            runCurrent()
            assertEquals(1, repository.requests.size)

            advanceTimeBy(1_000)
            runCurrent()
            assertEquals(2, repository.requests.size)

            live.stopUpdates()
            advanceTimeBy(5_000)
            runCurrent()
            assertEquals(2, repository.requests.size)
        }

    private class RecordingRepository : MatchesRepository {
        val requests = mutableListOf<LocalDate>()
        override suspend fun getMatchesForDate(date: LocalDate): List<TournamentGroup> {
            requests += date
            return emptyList()
        }
    }
}
