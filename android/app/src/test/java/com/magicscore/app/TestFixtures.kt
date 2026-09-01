package com.magicscore.app

import com.magicscore.app.data.remote.MatchDto
import com.magicscore.app.data.remote.CardsDto
import com.magicscore.app.data.remote.CountPairDto
import com.magicscore.app.data.remote.DecimalPairDto
import com.magicscore.app.data.remote.GoalkeepingDto
import com.magicscore.app.data.remote.MatchPredictionResponseDto
import com.magicscore.app.data.remote.MatchResultMarketDto
import com.magicscore.app.data.remote.MatchStatisticsDto
import com.magicscore.app.data.remote.MatchStatisticsResponseDto
import com.magicscore.app.data.remote.OverUnderDto
import com.magicscore.app.data.remote.PassingDto
import com.magicscore.app.data.remote.PredictionDto
import com.magicscore.app.data.remote.PredictionMarketsDto
import com.magicscore.app.data.remote.ScoreDto
import com.magicscore.app.data.remote.SeasonDto
import com.magicscore.app.data.remote.TeamDto
import com.magicscore.app.data.remote.TeamTotalsDto
import com.magicscore.app.data.remote.TournamentDto
import com.magicscore.app.data.remote.ShotsDto
import com.magicscore.app.data.remote.YesNoDto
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

fun statisticsResponse(
    matchId: Long = 1,
    available: Boolean = true,
    statistics: MatchStatisticsDto? = matchStatisticsDto(),
) = MatchStatisticsResponseDto(matchId, available, statistics)

fun matchStatisticsDto(
    expectedHome: Double? = 1.72,
    expectedAway: Double? = 0.84,
) = MatchStatisticsDto(
    expectedGoals = DecimalPairDto(expectedHome, expectedAway),
    shots = ShotsDto(
        total = CountPairDto(15, 8),
        onTarget = CountPairDto(6, 3),
        offTarget = CountPairDto(5, 3),
        blocked = CountPairDto(4, 2),
        insideBox = CountPairDto(10, 5),
        outsideBox = CountPairDto(5, 3),
    ),
    possession = DecimalPairDto(57.0, 43.0),
    corners = CountPairDto(7, 3),
    offsides = CountPairDto(2, 1),
    fouls = CountPairDto(11, 14),
    cards = CardsDto(CountPairDto(2, 3), CountPairDto(0, 1)),
    goalkeeping = GoalkeepingDto(CountPairDto(3, 5), DecimalPairDto(0.4, -0.2)),
    passing = PassingDto(
        total = CountPairDto(520, 390),
        accurate = CountPairDto(448, 315),
        accuracyPercent = DecimalPairDto(86.2, 80.8),
    ),
)

fun predictionResponse(
    matchId: Long = 1,
    available: Boolean = true,
    generatedAt: String? = "2026-09-01T10:30:00Z",
    prediction: PredictionDto? = PredictionDto(
        version = "predictions.v1",
        markets = PredictionMarketsDto(
            matchResult = MatchResultMarketDto(0.523, 0.271, 0.206),
            totalGoals = mapOf("2.5" to OverUnderDto(0.61, 0.39)),
            bothTeamsToScore = YesNoDto(0.57, 0.43),
            teamTotals = TeamTotalsDto(
                home = mapOf("1.5" to OverUnderDto(0.51, 0.49)),
            ),
        ),
    ),
) = MatchPredictionResponseDto(matchId, available, generatedAt, prediction)
