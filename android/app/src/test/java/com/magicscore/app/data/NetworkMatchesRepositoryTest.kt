package com.magicscore.app.data

import com.magicscore.app.data.remote.HealthDto
import com.magicscore.app.data.remote.MagicscoreApi
import com.magicscore.app.data.remote.MatchDto
import com.magicscore.app.data.remote.MatchPredictionResponseDto
import com.magicscore.app.data.remote.MatchStatisticsResponseDto
import com.magicscore.app.data.remote.PaginatedMatchesDto
import com.magicscore.app.domain.BackendHealth
import com.magicscore.app.matchDto
import java.time.LocalDate
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class NetworkMatchesRepositoryTest {
    private val date = LocalDate.of(2026, 9, 1)

    @Test
    fun `one-page day is fetched once`() = runTest {
        val api = FakeApi(
            pages = mapOf(1 to page(count = 2, ids = 1L..2L)),
        )

        val result = NetworkMatchesRepository(api).getMatchesForDate(date)

        assertEquals(listOf(1L, 2L), result.map { it.id })
        assertEquals(listOf(Request("2026-09-01", 1, 100)), api.requests)
    }

    @Test
    fun `multi-page day collects complete results using local page numbers`() = runTest {
        val api = FakeApi(
            pages = mapOf(
                1 to page(count = 205, ids = 1L..100L, next = "https://untrusted.test/anything"),
                2 to page(count = 205, ids = 101L..200L, next = "https://another.test/page"),
                3 to page(count = 205, ids = 201L..205L),
            ),
        )

        val result = NetworkMatchesRepository(api).getMatchesForDate(date)

        assertEquals(205, result.size)
        assertEquals(1L, result.first().id)
        assertEquals(205L, result.last().id)
        assertEquals(listOf(1, 2, 3), api.requests.map { it.page })
        assertEquals(setOf(100), api.requests.map { it.pageSize }.toSet())
    }

    @Test
    fun `malformed pagination cannot create an unbounded loop`() {
        val api = FakeApi(
            pages = mapOf(1 to page(count = 10_001, ids = 1L..100L, next = "matches/?page=2")),
        )
        val repository = NetworkMatchesRepository(api)

        assertThrows(MatchesRepositoryException.MalformedResponse::class.java) {
            runTest { repository.getMatchesForDate(date) }
        }
        assertEquals(1, api.requests.size)
    }

    @Test
    fun `incomplete final page is a controlled malformed response`() {
        val api = FakeApi(
            pages = mapOf(
                1 to page(count = 101, ids = 1L..100L, next = "matches/?page=2"),
                2 to page(count = 101, ids = 1L..0L),
            ),
        )
        val repository = NetworkMatchesRepository(api)

        assertThrows(MatchesRepositoryException.MalformedResponse::class.java) {
            runTest { repository.getMatchesForDate(date) }
        }
        assertEquals(2, api.requests.size)
    }

    @Test
    fun `health requires expected ok contract`() = runTest {
        assertEquals(
            BackendHealth.Online,
            NetworkMatchesRepository(FakeApi(health = HealthDto("ok"))).checkHealth(),
        )
        assertEquals(
            BackendHealth.Offline,
            NetworkMatchesRepository(FakeApi(health = HealthDto("unexpected"))).checkHealth(),
        )
    }

    private fun page(
        count: Int,
        ids: LongRange,
        next: String? = null,
    ) = PaginatedMatchesDto(
        count = count,
        next = next,
        previous = null,
        results = ids.map { matchDto(id = it) },
    )

    private data class Request(val date: String, val page: Int, val pageSize: Int)

    private class FakeApi(
        private val pages: Map<Int, PaginatedMatchesDto> = emptyMap(),
        private val health: HealthDto = HealthDto("ok"),
    ) : MagicscoreApi {
        val requests = mutableListOf<Request>()

        override suspend fun getHealth(): HealthDto = health

        override suspend fun getMatches(
            date: String,
            page: Int,
            pageSize: Int,
        ): PaginatedMatchesDto {
            requests += Request(date, page, pageSize)
            return requireNotNull(pages[page])
        }

        override suspend fun getMatch(id: Long): MatchDto = error("Not used")

        override suspend fun getMatchStatistics(id: Long): MatchStatisticsResponseDto = error("Not used")

        override suspend fun getMatchPredictions(id: Long): MatchPredictionResponseDto = error("Not used")
    }
}
