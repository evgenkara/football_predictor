package com.magicscore.app.data

import com.magicscore.app.data.remote.MatchDto
import com.magicscore.app.domain.MatchStatus
import com.magicscore.app.matchDto
import java.time.Instant
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

class MatchMapperTest {
    @Test
    fun `canonical match maps to provider-neutral domain`() {
        val match = matchDto(status = "finished", scoreHome = 2, scoreAway = 1).toDomain()

        assertEquals(1L, match.id)
        assertEquals(Instant.parse("2026-09-01T18:30:00Z"), match.kickoff)
        assertEquals(MatchStatus.Finished, match.status)
        assertEquals("Alpha FC", match.homeTeam.name)
        assertEquals("Test League 10", match.tournament.name)
        assertEquals(2, match.score.home)
        assertEquals(1, match.score.away)
    }

    @Test
    fun `nullable score remains nullable`() {
        val match = matchDto(scoreHome = null, scoreAway = null).toDomain()

        assertNull(match.score.home)
        assertNull(match.score.away)
        assertFalse(match.score.isComplete)
    }

    @Test
    fun `unknown future status maps safely to Unknown`() {
        assertEquals(MatchStatus.Unknown, matchDto(status = "future_status").toDomain().status)
    }

    @Test
    fun `serialized DTO contains only canonical public match fields`() {
        val json = Json.encodeToString<MatchDto>(matchDto())

        assertFalse(json.contains("provider", ignoreCase = true))
        assertFalse(json.contains("sofascore", ignoreCase = true))
        assertFalse(json.contains("api_football", ignoreCase = true))
        assertFalse(json.contains("raw_data", ignoreCase = true))
        assertEquals(
            setOf("id", "kickoff_at", "status", "home_team", "away_team", "tournament", "season", "score"),
            Json.parseToJsonElement(json).jsonObject.keys,
        )
    }
}
