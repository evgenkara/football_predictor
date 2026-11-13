package com.magicscore.app.data

import com.magicscore.app.domain.TournamentSummary
import java.util.Locale

/**
 * Compatibility for servers published before api_football_id was added to /home/.
 * Exact country AND exact league name are required: Austrian Bundesliga and
 * English women's leagues must never be confused with default favourites.
 * Native provider ID always wins when it is present.
 */
fun supportedLeagueId(tournament: TournamentSummary): Int? {
    tournament.apiFootballId?.let { return it }
    val code = tournament.countryCode.orEmpty().trim().uppercase(Locale.ROOT)
    val country = tournament.country.orEmpty().trim().lowercase(Locale.ROOT)
    val name = tournament.name.trim().lowercase(Locale.ROOT)
        .replace('’', '\'').replace('ʼ', '\'').replace('‐', '-')
        .replace(Regex("\\s+"), " ")

    fun countryIs(vararg codes: String, names: Set<String>) =
        code in codes || country in names

    return when {
        countryIs("ENG", "GB-ENG", names = setOf("england", "англия", "англія")) &&
            name in setOf("premier league", "премьер-лига", "прем'єр-ліга", "премьер лига") -> 39
        countryIs("ESP", "ES", names = setOf("spain", "испания", "іспанія")) &&
            name in setOf("la liga", "laliga", "ла лига", "ла ліга") -> 140
        countryIs("ITA", "IT", names = setOf("italy", "италия", "італія")) &&
            name in setOf("serie a", "серия а", "серія а", "серия a", "серія a") -> 135
        countryIs("DEU", "GER", "DE", names = setOf("germany", "германия", "німеччина")) &&
            name in setOf("bundesliga", "бундеслига", "бундесліга") -> 78
        countryIs("FRA", "FR", names = setOf("france", "франция", "франція")) &&
            name in setOf("ligue 1", "лига 1", "ліга 1") -> 61
        countryIs("UKR", "UA", names = setOf("ukraine", "украина", "україна")) &&
            name in setOf("premier league", "ukrainian premier league", "premier liha",
                "премьер-лига", "прем'єр-ліга", "упл") -> 333
        else -> null
    }
}

fun isFavouriteTournament(
    tournament: TournamentSummary,
    leagueIds: Set<Int>,
    tournamentIds: Set<Long>,
): Boolean = (supportedLeagueId(tournament) in leagueIds) || tournament.id in tournamentIds

fun favouriteLeagueOrder(
    tournament: TournamentSummary,
    leagueIds: Set<Int>,
    tournamentIds: Set<Long>,
): Int {
    val known = supportedLeagueId(tournament)
    if (known in leagueIds) {
        val order = listOf(39, 140, 135, 78, 61, 333)
        return order.indexOf(known).takeIf { it >= 0 } ?: 6
    }
    return if (tournament.id in tournamentIds) 6 else 100
}
