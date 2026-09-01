package com.magicscore.app.domain

import com.magicscore.app.matchSummary
import java.time.Clock
import java.time.Instant
import java.time.ZoneId
import java.time.ZoneOffset
import java.util.Locale
import org.junit.Assert.assertEquals
import org.junit.Test

class MatchCenterTest {
    @Test
    fun `today uses UTC rather than a device-local calendar day`() {
        val instant = Instant.parse("2026-09-01T23:30:00Z")
        val clockWithNonUtcZone = Clock.fixed(instant, ZoneId.of("America/Los_Angeles"))

        assertEquals("2026-09-01", utcToday(clockWithNonUtcZone).toString())
    }

    @Test
    fun `previous and next date arithmetic use calendar days`() {
        val date = java.time.LocalDate.of(2026, 3, 1)

        assertEquals("2026-02-28", date.minusDays(1).toString())
        assertEquals("2026-03-02", date.plusDays(1).toString())
    }

    @Test
    fun `groups matches by tournament and orders groups by earliest kickoff`() {
        val matches = listOf(
            matchSummary(id = 3, tournamentId = 30, kickoff = "2026-09-01T19:00:00Z"),
            matchSummary(id = 2, tournamentId = 20, kickoff = "2026-09-01T17:00:00Z"),
            matchSummary(id = 1, tournamentId = 30, kickoff = "2026-09-01T18:00:00Z"),
        )

        val groups = groupMatchesByTournament(matches)

        assertEquals(listOf(20L, 30L), groups.map { it.tournament.id })
        assertEquals(listOf(1L, 3L), groups[1].matches.map { it.id })
    }

    @Test
    fun `matches order by kickoff then canonical ID`() {
        val sameKickoff = "2026-09-01T18:00:00Z"
        val groups = groupMatchesByTournament(
            listOf(
                matchSummary(id = 9, kickoff = sameKickoff),
                matchSummary(id = 4, kickoff = "2026-09-01T17:00:00Z"),
                matchSummary(id = 2, kickoff = sameKickoff),
            ),
        )

        assertEquals(listOf(4L, 2L, 9L), groups.single().matches.map { it.id })
    }

    @Test
    fun `UTC kickoff formats in a deterministic device-local timezone`() {
        val match = matchSummary(kickoff = "2026-09-01T18:30:00Z")

        assertEquals(
            "11:30 AM",
            formatKickoffTime(match, ZoneId.of("America/Los_Angeles"), Locale.US),
        )
        assertEquals(
            "18:30",
            formatKickoffTime(match, ZoneOffset.UTC, Locale.UK),
        )
    }
}
