package com.magicscore.app.domain

import java.time.Clock
import java.time.LocalDate
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.util.Locale

fun utcToday(clock: Clock = Clock.systemUTC()): LocalDate = LocalDate.now(clock.withZone(ZoneOffset.UTC))

fun groupMatchesByTournament(matches: List<MatchSummary>): List<TournamentGroup> {
    val matchOrder = compareBy<MatchSummary>({ it.kickoff }, { it.id })

    return matches
        .groupBy { it.tournament.id }
        .values
        .map { tournamentMatches ->
            val orderedMatches = tournamentMatches.sortedWith(matchOrder)
            TournamentGroup(
                tournament = orderedMatches.first().tournament,
                matches = orderedMatches,
            )
        }
        .sortedWith(compareBy({ it.matches.first().kickoff }, { it.tournament.id }))
}

fun formatSelectedApiDate(
    date: LocalDate,
    locale: Locale = Locale.getDefault(),
): String = DateTimeFormatter.ofLocalizedDate(FormatStyle.MEDIUM).withLocale(locale).format(date)

fun formatKickoffTime(
    match: MatchSummary,
    zoneId: ZoneId = ZoneId.systemDefault(),
    locale: Locale = Locale.getDefault(),
): String = DateTimeFormatter
    .ofLocalizedTime(FormatStyle.SHORT)
    .withLocale(locale)
    .withZone(zoneId)
    .format(match.kickoff)
