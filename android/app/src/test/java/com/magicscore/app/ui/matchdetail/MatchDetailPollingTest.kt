package com.magicscore.app.ui.matchdetail

import androidx.lifecycle.SavedStateHandle
import com.magicscore.app.data.LookupResult
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.domain.MatchDetail
import com.magicscore.app.domain.MatchScore
import com.magicscore.app.domain.MatchStatus
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.domain.PlayerDetail
import com.magicscore.app.domain.TeamDetail
import com.magicscore.app.domain.TeamSummary
import com.magicscore.app.domain.TournamentSummary
import com.magicscore.app.ui.MainDispatcherRule
import java.time.Instant
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class MatchDetailPollingTest {
    @get:Rule val mainDispatcherRule = MainDispatcherRule()

    @Test fun `scheduled match polls only while detail screen is visible`() = runTest(mainDispatcherRule.dispatcher) {
        val repository = RecordingRepository()
        val viewModel = MatchDetailViewModel(SavedStateHandle(mapOf("id" to "9")), repository)
        runCurrent()
        assertEquals(1, repository.matchRequests)

        viewModel.startUpdates()
        runCurrent()
        assertEquals(2, repository.matchRequests)

        advanceTimeBy(MatchDetailViewModel.POLL_INTERVAL_MILLIS)
        runCurrent()
        assertEquals(3, repository.matchRequests)

        viewModel.stopUpdates()
        advanceTimeBy(MatchDetailViewModel.POLL_INTERVAL_MILLIS * 2)
        runCurrent()
        assertEquals(3, repository.matchRequests)
    }

    private class RecordingRepository : MatchDetailRepository {
        var matchRequests = 0
        override suspend fun getMatch(id: Long): LookupResult<MatchDetail> {
            matchRequests += 1
            return LookupResult.Found(detail())
        }
        override suspend fun getTeam(id: Long): LookupResult<TeamDetail> = error("not used")
        override suspend fun getPlayer(id: Long): LookupResult<PlayerDetail> = error("not used")
    }

    private companion object {
        fun detail(): MatchDetail {
            val home = TeamSummary(1, "Home", null)
            val away = TeamSummary(2, "Away", null)
            return MatchDetail(
                match = MatchSummary(
                    9, Instant.parse("2026-11-07T12:00:00Z"), MatchStatus.Scheduled,
                    home, away, TournamentSummary(3, "League", null, null, null), MatchScore(null, null),
                ),
                generatedAt = "2026-11-07T10:00:00Z", accessState = "LOCKED",
                statistics = emptyList(), events = emptyList(), lineups = null,
                headToHead = emptyList(), standings = null, publicPrediction = null,
            )
        }
    }
}
