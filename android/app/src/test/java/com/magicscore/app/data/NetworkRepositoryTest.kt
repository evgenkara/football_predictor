package com.magicscore.app.data

import com.magicscore.app.data.remote.HomeDto
import com.magicscore.app.data.remote.MagicscoreApi
import com.magicscore.app.data.remote.MatchDetailDto
import com.magicscore.app.data.remote.PlayerDetailDto
import com.magicscore.app.data.remote.MatchAnalysisDto
import com.magicscore.app.data.remote.TeamDetailDto
import com.magicscore.app.data.remote.SearchDto
import com.magicscore.app.data.remote.CompetitionDetailDto
import java.io.IOException
import java.time.LocalDate
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertThrows
import org.junit.Test
import org.junit.Assert.assertEquals

class NetworkRepositoryTest {
    @Test fun `legacy Android Kyiv timezone is canonicalized for backend`() {
        assertEquals("Europe/Kyiv", apiTimezone("Europe/Kiev"))
        assertEquals("Europe/London", apiTimezone("Europe/London"))
    }

    @Test fun `selected application language overrides system language`() {
        assertEquals("en", apiLanguage("en", "ru"))
        assertEquals("uk", apiLanguage("", "uk"))
        assertEquals("en", apiLanguage("de", "de"))
    }

    @Test fun `connectivity errors have stable repository type`() = runTest {
        val repository = NetworkMatchesRepository(FailingApi())
        try {
            repository.getMatchesForDate(LocalDate.of(2026, 11, 7))
            throw AssertionError("Expected connectivity failure")
        } catch (_: RepositoryException.Connectivity) { }
    }

    @Test fun `invalid canonical id is rejected before network`() = runTest {
        val repository = NetworkMatchDetailRepository(FailingApi())
        try {
            repository.getMatch(0)
            throw AssertionError("Expected invalid ID failure")
        } catch (_: IllegalArgumentException) { }
    }

    private class FailingApi : MagicscoreApi {
        override suspend fun search(query: String, language: String): SearchDto = throw IOException("offline")
        override suspend fun getHome(date: String, timezone: String, language: String): HomeDto = throw IOException("offline")
        override suspend fun getMatch(id: Long, language: String): MatchDetailDto = throw IOException("offline")
        override suspend fun getTeam(id: Long, language: String): TeamDetailDto = throw IOException("offline")
        override suspend fun getCompetition(id: Long, language: String): CompetitionDetailDto = throw IOException("offline")
        override suspend fun getPlayer(id: Long, language: String): PlayerDetailDto = throw IOException("offline")
        override suspend fun getMatchAnalysis(id: Long, language: String): MatchAnalysisDto = throw IOException("offline")
    }
}
