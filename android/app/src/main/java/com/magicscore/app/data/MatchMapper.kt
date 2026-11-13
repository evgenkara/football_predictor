package com.magicscore.app.data

import com.magicscore.app.data.remote.LeagueDto
import com.magicscore.app.data.remote.LeagueGroupDto
import com.magicscore.app.data.remote.MatchDto
import com.magicscore.app.data.remote.StandingRowDto
import com.magicscore.app.data.remote.StandingsDto
import com.magicscore.app.domain.MatchScore
import com.magicscore.app.domain.MatchStatus
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.domain.StandingRow
import com.magicscore.app.domain.StandingGroup
import com.magicscore.app.domain.Standings
import com.magicscore.app.domain.TeamSummary
import com.magicscore.app.domain.TournamentGroup
import com.magicscore.app.domain.TournamentSummary
import java.time.OffsetDateTime
import java.time.format.DateTimeFormatter

internal fun LeagueGroupDto.toDomain() = TournamentGroup(
    tournament = TournamentSummary(id, displayName, countryName ?: country, countryCode, logo, apiFootballId),
    matches = matches.map { it.toDomain(asLeague()) },
)

private fun LeagueGroupDto.asLeague() = LeagueDto(
    id = id, name = name, displayName = displayName, country = country,
    countryName = countryName, countryCode = countryCode, logo = logo,
    apiFootballId = apiFootballId,
)

internal fun MatchDto.toDomain(fallbackLeague: LeagueDto? = null): MatchSummary {
    require(id > 0 && home.id > 0 && away.id > 0) { "Canonical IDs must be positive." }
    val actualLeague = league ?: fallbackLeague
        ?: throw IllegalArgumentException("Match league is missing.")
    require(actualLeague.id > 0) { "Canonical league ID must be positive." }
    return MatchSummary(
        id = id,
        kickoff = OffsetDateTime.parse(kickoff, DateTimeFormatter.ISO_OFFSET_DATE_TIME).toInstant(),
        status = MatchStatus.fromPublicValue(status),
        homeTeam = TeamSummary(home.id, home.displayName, home.logo),
        awayTeam = TeamSummary(away.id, away.displayName, away.logo),
        tournament = TournamentSummary(
            actualLeague.id, actualLeague.displayName,
            actualLeague.countryName ?: actualLeague.country,
            actualLeague.countryCode, actualLeague.logo, actualLeague.apiFootballId,
        ),
        score = MatchScore(score.home, score.away),
        statusShort = statusShort,
        statusMinute = statusMinute,
        statusExtra = statusExtra,
    )
}

internal fun StandingsDto.toDomain() = Standings(
    leagueName = leagueName,
    rows = rows.map(StandingRowDto::toDomain),
    groups = displayGroups.map { group ->
        StandingGroup(group.key, group.label, group.rows.map(StandingRowDto::toDomain))
    }.filter { it.rows.isNotEmpty() },
)

private fun StandingRowDto.toDomain() = StandingRow(
    rank, teamId, teamDisplayName.ifBlank { teamName }, played,
    goalDiff, points, isMatchTeam, teamLogo,
)
