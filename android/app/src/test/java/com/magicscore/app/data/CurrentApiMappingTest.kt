package com.magicscore.app.data

import com.magicscore.app.data.remote.HomeDto
import com.magicscore.app.data.remote.MatchDetailDto
import com.magicscore.app.data.remote.MatchAnalysisDto
import com.magicscore.app.data.remote.PlayerDetailDto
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
        assertEquals(39, group.tournament.apiFootballId)
        assertEquals(67, group.matches.single().statusMinute)
    }

    @Test fun `detail maps nested sections and verified player ids`() {
        val detail = json.decodeFromString<MatchDetailDto>(DETAIL_JSON).toDomain()
        assertEquals("PUBLIC", detail.accessState)
        assertEquals("58%", detail.statistics.single().home)
        assertEquals("Goal", detail.events.single().detail)
        val homeLineup = requireNotNull(detail.lineups?.home)
        assertTrue(homeLineup.playersHaveApiIds)
        assertEquals(123L, homeLineup.starters.single().id)
        assertEquals(50f, homeLineup.starters.single().pitchX)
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
        assertEquals("https://img.test/team.png", row.teamLogo)
    }

    @Test fun `analysis hides h2h narrative from overview`() {
        val analysis = json.decodeFromString<MatchAnalysisDto>(ANALYSIS_JSON).toDomain()
        assertEquals("READY", analysis.accessState)
        assertEquals(listOf("model_view"), analysis.sections.map { it.type })
    }

    @Test fun `player accepts current object career table contract`() {
        val player = json.decodeFromString<PlayerDetailDto>(PLAYER_JSON).toDomain()
        assertEquals(402833L, player.id)
        assertEquals("M. Karmoun", player.name)
    }

    @Test fun `player shows full verified season career transfer and injury data`() {
        val payload = json.decodeFromString<PlayerDetailDto>(
            """{"schema_version":1,"player":{"id":402833,"name":"Player","position":"Goalkeeper","height":"190 cm"},
            "statistics":[{"team":"Leeds","league":"Premier League","season":2026,"appearances":8,
                "goals":0,"minutes":720,"rating":"7.28"}],
            "career_table":{"clubs":[{"period":"2026","team":"Leeds","appearances":8,"goals":0,
                "source":"API-Football","is_period":false}],"national":[],"unclassified":[]},
            "transfers":[{"date_display":"01.07.2026","from_team":"Burnley","to_team":"Leeds","type":"Transfer"}],
            "injury_reports":[{"date_display":"02.09.2026","reason":"Muscle injury","team":"Leeds"}]}"""
        ).toDomain()
        assertEquals("Goalkeeper", payload.position)
        assertEquals("2026", payload.statisticsBySeason.single().year)
        assertEquals("720", payload.statisticsBySeason.single().minutes)
        assertEquals("0", payload.statisticsBySeason.single().goals)
        assertEquals("Leeds", payload.career.single().team)
        assertEquals("clubs", payload.career.single().category)
        assertEquals("Burnley", payload.transfers.single().from)
        assertEquals("Muscle injury", payload.injuries.single().reason)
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
          "leagues":[{"id":1,"api_football_id":39,"name":"Premier League","display_name":"Premier League","country":"England","matches":[{
            "id":9,"fixture_id":"99","kickoff":"2026-11-07T18:00:00+00:00","status":"live","status_short":"2H","status_minute":67,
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
            "lineups":{"home":{"team":"Arsenal","formation":"4-3-3","coach":"Coach","api_player_ids":true,"start":[{"id":123,"name":"A Player","number":9,"pos":"F"}],"pitch_players":[{"id":123,"name":"A Player","number":9,"pos":"F","pitch_x":50.0,"pitch_y":80.0}],"subs":[]},"away":null},
            "h2h":[],"standings":null}}
        """
        const val NULL_MATCH_STANDINGS_JSON = """{
          "schema_version":1,"generated_at":"2026-11-07T10:00:00+00:00","access":{"state":"LOCKED"},
          "match":{"id":9,"kickoff":"2026-11-07T18:00:00+00:00","status":"scheduled",
            "home":{"id":10,"name":"Home"},"away":{"id":11,"name":"Away"},"score":{"home":null,"away":null},
            "league":{"id":1,"name":"Second League"}},
          "prediction":null,"official_pick":null,"sections":{"statistics":[],"events":[],"lineups":null,"h2h":[],
            "standings":{"available":true,"league_name":"Second League","rows":[{"rank":null,"team_id":101,
              "team_name":"Incomplete FC","team_logo":"https://img.test/team.png","played":null,"goal_diff":null,"points":null,"is_match_team":true}]}}}
        """
        const val ANALYSIS_JSON = """{"access":{"state":"READY"},"narrative":{"title":"Analysis","summary":"Summary","sections":[{"type":"model_view","title":"Model","text":"Text"},{"type":"h2h","title":"H2H","text":"Meetings"}],"conclusion":"Conclusion"}}"""
        const val PLAYER_JSON = """{"schema_version":1,"player":{"id":402833,"name":"M. Karmoun"},"statistics":[],"career_table":{"clubs":[],"national":[]},"transfers":[],"injury_reports":[]}"""
        const val NULL_TEAM_STANDINGS_JSON = """{
          "schema_version":1,"team":{"id":10,"name":"Home","display_name":"Home"},
          "recent_matches":[],"upcoming_matches":[],"standings":{"available":true,"league_name":"Second League",
            "rows":[{"rank":null,"team_id":101,"team_name":"Incomplete FC","played":null,"goal_diff":null,
              "points":null,"is_match_team":true}]}}
        """
    }
}
