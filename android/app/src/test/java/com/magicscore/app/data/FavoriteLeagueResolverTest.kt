package com.magicscore.app.data

import com.magicscore.app.domain.TournamentSummary
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class FavoriteLeagueResolverTest {
    private fun league(name: String, country: String, code: String = "") =
        TournamentSummary(10L, name, country, code, null)

    @Test fun `six defaults recognized without new API field`() {
        assertEquals(39, supportedLeagueId(league("Премьер-лига", "Англия")))
        assertEquals(140, supportedLeagueId(league("Ла Лига", "Испания")))
        assertEquals(135, supportedLeagueId(league("Serie A", "Italy")))
        assertEquals(78, supportedLeagueId(league("Бундеслига", "Германия")))
        assertEquals(61, supportedLeagueId(league("Ligue 1", "France")))
        assertEquals(333, supportedLeagueId(league("Прем'єр-ліга", "Україна")))
    }

    @Test fun `country disambiguation prevents false favourites`() {
        assertEquals(null, supportedLeagueId(league("Bundesliga", "Австрия", "AUT")))
        assertEquals(null, supportedLeagueId(league("Premier League", "South Africa", "ZAF")))
        assertEquals(null, supportedLeagueId(league("FA WSL", "England", "ENG")))
    }

    @Test fun `canonical tournament favourites remain independent`() {
        val other = league("Australian Championship", "Australia", "AUS")
        assertFalse(isFavouriteTournament(other, DEFAULT_FAVORITE_LEAGUE_IDS, emptySet()))
        assertTrue(isFavouriteTournament(other, DEFAULT_FAVORITE_LEAGUE_IDS, setOf(10L)))
        assertEquals(6, favouriteLeagueOrder(other, DEFAULT_FAVORITE_LEAGUE_IDS, setOf(10L)))
        assertEquals(0, favouriteLeagueOrder(league("Premier League", "England"),
            DEFAULT_FAVORITE_LEAGUE_IDS, emptySet()))
    }

    @Test fun `native provider id takes priority over name fallback`() {
        val other = TournamentSummary(10, "Premier League", "England", "ENG", null, 999)
        assertEquals(999, supportedLeagueId(other))
    }
}
