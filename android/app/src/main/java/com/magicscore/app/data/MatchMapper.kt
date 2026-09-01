package com.magicscore.app.data

import com.magicscore.app.data.remote.MatchDto
import com.magicscore.app.domain.MatchScore
import com.magicscore.app.domain.MatchStatus
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.domain.SeasonSummary
import com.magicscore.app.domain.TeamSummary
import com.magicscore.app.domain.TournamentSummary
import java.time.OffsetDateTime
import java.time.format.DateTimeFormatter

internal fun MatchDto.toDomain(): MatchSummary {
    require(id > 0 && homeTeam.id > 0 && awayTeam.id > 0 && tournament.id > 0 && season.id > 0) {
        "Canonical resource IDs must be positive."
    }

    return MatchSummary(
        id = id,
        kickoff = OffsetDateTime.parse(kickoffAt, DateTimeFormatter.ISO_OFFSET_DATE_TIME).toInstant(),
        status = MatchStatus.fromPublicValue(status),
        homeTeam = TeamSummary(homeTeam.id, homeTeam.name, homeTeam.shortName),
        awayTeam = TeamSummary(awayTeam.id, awayTeam.name, awayTeam.shortName),
        tournament = TournamentSummary(tournament.id, tournament.name, tournament.countryCode),
        season = SeasonSummary(season.id, season.name),
        score = MatchScore(score.home, score.away),
    )
}
