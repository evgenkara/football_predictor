package com.magicscore.app.data

import com.magicscore.app.data.remote.HomeDto
import com.magicscore.app.data.remote.MatchDetailDto
import com.magicscore.app.data.remote.TeamDetailDto
import com.magicscore.app.data.remote.StandingRowDto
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
        val homeLineup = requireNotNull(detail.lineups?.home)
        assertTrue(homeLineup.playersHaveApiIds)
        assertEquals(123L, homeLineup.starters.single().id)
        assertEquals("Home win", detail.publicPrediction!!.label)
    }

    @Test fun `locked access never exposes prediction`() {
        val locked = json.decodeFromString<MatchDetailDto>(DETAIL_JSON.replace("PUBLIC", "LOCKED")).toDomain()
        assertNull(locked.publicPrediction)
    }

    @Test fun `match detail accepts incomplete standings without inventing zeroes`() {
        val row = json.decodeFromString<MatchDetailDto>(NULL_MATCH_STANDINGS_JSON)
            .toDomain().standings!!.rows.single()
        assertNull(row.rank)
        assertNull(row.played)
        assertNull(row.goalDiff)
        assertNull(row.points)
    }

    @Test fun `team detail accepts incomplete standings without inventing zeroes`() {
        val row = json.decodeFromString<TeamDetailDto>(NULL_TEAM_STANDINGS_JSON)
            .toDomain().standings!!.rows.single()
        assertNull(row.rank)
        assertNull(row.played)
        assertNull(row.goalDiff)
        assertNull(row.points)
    }

    @Test fun `standings nullable result columns never fabricate zeroes`() {
        val row = json.decodeFromString<StandingRowDto>(
            """{"rank":null,"played":null,"win":null,"draw":null,"lose":null,"points":null,"goal_diff":null}"""
        )
        assertNull(row.rank)
        assertNull(row.played)
        assertNull(row.win)
        assertNull(row.draw)
        assertNull(row.lose)
        assertNull(row.points)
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
        const val NULL_MATCH_STANDINGS_JSON = """{
          "schema_version":1,"generated_at":"2026-11-07T10:00:00+00:00","access":{"state":"LOCKED"},
          "match":{"id":9,"kickoff":"2026-11-07T18:00:00+00:00","status":"scheduled",
            "home":{"id":10,"name":"Home"},"away":{"id":11,"name":"Away"},"score":{"home":null,"away":null},
            "league":{"id":1,"name":"Second League"}},
          "prediction":null,"official_pick":null,"sections":{"statistics":[],"events":[],"lineups":null,"h2h":[],
            "standings":{"available":true,"league_name":"Second League","rows":[{"rank":null,"team_id":101,
              "team_name":"Incomplete FC","played":null,"goal_diff":null,"points":null,"is_match_team":true}]}}}
        """
        const val NULL_TEAM_STANDINGS_JSON = """{
          "schema_version":1,"team":{"id":10,"name":"Home","display_name":"Home"},
          "recent_matches":[],"upcoming_matches":[],"standings":{"available":true,"league_name":"Second League",
            "rows":[{"rank":null,"team_id":101,"team_name":"Incomplete FC","played":null,"goal_diff":null,
              "points":null,"is_match_team":true}]}}
        """
    }
}
