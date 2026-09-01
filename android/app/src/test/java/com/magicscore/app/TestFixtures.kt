package com.magicscore.app

import com.magicscore.app.data.remote.MatchDto
import com.magicscore.app.data.remote.ScoreDto
import com.magicscore.app.data.remote.SeasonDto
import com.magicscore.app.data.remote.TeamDto
import com.magicscore.app.data.remote.TournamentDto
import com.magicscore.app.domain.MatchScore
import com.magicscore.app.domain.MatchStatus
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.domain.SeasonSummary
import com.magicscore.app.domain.TeamSummary
import com.magicscore.app.domain.TournamentSummary
import java.time.Instant

fun matchDto(
    id: Long = 1,
    kickoff: String = "2026-09-01T18:30:00Z",
    status: String = "scheduled",
    tournamentId: Long = 10,
    scoreHome: Int? = null,
    scoreAway: Int? = null,
): MatchDto = MatchDto(
    id = id,
    kickoffAt = kickoff,
    status = status,
    homeTeam = TeamDto(1, "Alpha FC", "Alpha"),
    awayTeam = TeamDto(2, "Beta United", "Beta"),
    tournament = TournamentDto(tournamentId, "Test League $tournamentId", "GB"),
    season = SeasonDto(20, "2026/27"),
    score = ScoreDto(scoreHome, scoreAway),
)

fun matchSummary(
    id: Long = 1,
    kickoff: String = "2026-09-01T18:30:00Z",
    status: MatchStatus = MatchStatus.Scheduled,
    tournamentId: Long = 10,
    scoreHome: Int? = null,
    scoreAway: Int? = null,
): MatchSummary = MatchSummary(
    id = id,
    kickoff = Instant.parse(kickoff),
    status = status,
    homeTeam = TeamSummary(1, "Alpha FC", "Alpha"),
    awayTeam = TeamSummary(2, "Beta United", "Beta"),
    tournament = TournamentSummary(tournamentId, "Test League $tournamentId", "GB"),
    season = SeasonSummary(20, "2026/27"),
    score = MatchScore(scoreHome, scoreAway),
)
