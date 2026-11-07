package com.magicscore.app.data

import com.magicscore.app.data.remote.HomeDto
import com.magicscore.app.data.remote.MatchDetailDto
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CurrentApiMappingTest {
    private val json = Json { ignoreUnknownKeys = true }

    @Test fun `home response maps grouped current contract`() {
        val dto = json.decodeFromString<HomeDto>(HOME_JSON)
        val group = dto.leagues.single().toDomain()
        assertEquals("Premier League", group.tournament.name)
        assertEquals("Arsenal", group.matches.single().homeTeam.name)
        assertEquals(2, group.matches.single().score.home)
    }

    @Test fun `detail maps nested sections and verified player ids`() {
        val detail = json.decodeFromString<MatchDetailDto>(DETAIL_JSON).toDomain()
        assertEquals("PUBLIC", detail.accessState)
        assertEquals("58%", detail.statistics.single().home)
        assertEquals("Goal", detail.events.single().detail)
        assertTrue(detail.lineups!!.home!!.playersHaveApiIds)
        assertEquals(123L, detail.lineups.home!!.starters.single().id)
        assertEquals("Home win", detail.publicPrediction!!.label)
    }

    @Test fun `locked access never exposes prediction`() {
        val locked = json.decodeFromString<MatchDetailDto>(DETAIL_JSON.replace("PUBLIC", "LOCKED")).toDomain()
        assertNull(locked.publicPrediction)
    }

    private companion object {
        const val HOME_JSON = """{
          "schema_version":1,"generated_at":"2026-11-07T10:00:00+00:00","date":"2026-11-07",
          "leagues":[{"id":1,"name":"Premier League","display_name":"Premier League","country":"England","matches":[{
            "id":9,"fixture_id":"99","kickoff":"2026-11-07T18:00:00+00:00","status":"live",
            "home":{"id":10,"name":"Arsenal","display_name":"Arsenal"},
            "away":{"id":11,"name":"Chelsea","display_name":"Chelsea"},"score":{"home":2,"away":1},"prediction":null
          }]}]}
        """
        const val DETAIL_JSON = """{
          "schema_version":1,"generated_at":"2026-11-07T10:00:00+00:00","access":{"state":"PUBLIC"},
          "match":{"id":9,"kickoff":"2026-11-07T18:00:00+00:00","status":"live",
            "home":{"id":10,"name":"Arsenal","display_name":"Arsenal"},"away":{"id":11,"name":"Chelsea","display_name":"Chelsea"},
            "score":{"home":2,"away":1},"league":{"id":1,"name":"Premier League","display_name":"Premier League"}},
          "prediction":{"prediction_label":"Home win","confidence":67},"official_pick":null,
          "sections":{"statistics":[{"key":"Ball Possession","label":"Possession","home":"58%","away":"42%","home_share":58.0,"away_share":42.0}],
            "events":[{"minute":"51′","side":"home","icon":"⚽","kind":"goal","type":"Goal","detail":"Goal","player":"A Player","team":"Arsenal"}],
            "lineups":{"home":{"team":"Arsenal","formation":"4-3-3","coach":"Coach","api_player_ids":true,"start":[{"id":123,"name":"A Player","number":9,"pos":"F"}],"subs":[]},"away":null},
            "h2h":[],"standings":null}}
        """
    }
}
