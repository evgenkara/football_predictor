package com.magicscore.app.domain

data class MatchDetail(
    val match: MatchSummary,
    val generatedAt: String,
    val accessState: String,
    val statistics: List<MatchStatistic>,
    val events: List<MatchEvent>,
    val lineups: Lineups?,
    val headToHead: List<MatchSummary>,
    val standings: Standings?,
    val publicPrediction: PublicPrediction?,
    val analysis: MatchAnalysis? = null,
    val analysisLoadFailed: Boolean = false,
)

data class MatchStatistic(
    val key: String, val label: String, val home: String, val away: String,
    val homeShare: Float?, val awayShare: Float?,
)
data class MatchEvent(
    val minute: String, val side: String, val icon: String, val kind: String,
    val detail: String, val player: String, val assist: String, val team: String,
    val periodHeader: String?, val goalScore: String?,
)
data class Lineups(val home: Lineup?, val away: Lineup?)
data class Lineup(
    val team: String, val formation: String, val coach: String,
    val playersHaveApiIds: Boolean, val starters: List<LineupPlayer>,
    val substitutes: List<LineupPlayer>,
)
data class LineupPlayer(
    val id: Long?, val name: String, val number: Int?, val position: String,
    val photo: String?, val nationalityFlag: String,
    val pitchX: Float? = null, val pitchY: Float? = null,
)
data class Standings(
    val leagueName: String,
    val rows: List<StandingRow>,
    val groups: List<StandingGroup> = emptyList(),
)
data class StandingGroup(val key: String, val label: String, val rows: List<StandingRow>)
data class StandingRow(
    val rank: Int?, val teamId: Long?, val teamName: String, val played: Int?,
    val goalDiff: Int?, val points: Int?, val highlighted: Boolean,
    val teamLogo: String? = null,
)
data class PublicPrediction(val label: String, val confidence: Int?)
data class MatchAnalysis(
    val accessState: String,
    val title: String? = null,
    val summary: String? = null,
    val sections: List<AnalysisSection> = emptyList(),
    val conclusion: String? = null,
    val dataQualityNote: String? = null,
)
data class AnalysisSection(val type: String, val title: String, val text: String)
data class TeamDetail(
    val team: TeamSummary, val country: String?,
    val league: TournamentSummary?,
    val recentMatches: List<MatchSummary>, val upcomingMatches: List<MatchSummary>,
    val squad: List<TeamSquadPlayer>,
    val standings: Standings?,
)
data class TeamSquadPlayer(
    val apiPlayerId: Long?, val name: String, val number: Int?,
    val position: String, val photo: String?, val nationality: String,
)
data class CompetitionDetail(
    val competition: TournamentSummary,
    val recentMatches: List<MatchSummary>,
    val upcomingMatches: List<MatchSummary>,
)
data class PlayerDetail(
    val id: Long, val name: String, val photo: String?, val nationality: String?,
    val age: String?, val facts: List<Pair<String, String>>,
    val position: String? = null,
    val shirtNumber: String? = null,
    val birthDate: String? = null,
    val height: String? = null,
    val weight: String? = null,
    val statisticsBySeason: List<PlayerSeason> = emptyList(),
    val career: List<PlayerCareer> = emptyList(),
    val transfers: List<PlayerTransfer> = emptyList(),
    val injuries: List<PlayerInjury> = emptyList(),
)

data class PlayerSeason(
    val year: String?, val team: String, val league: String,
    val appearances: String?, val goals: String?, val assists: String?,
    val minutes: String?, val rating: String?, val saves: String?,
)

data class PlayerCareer(
    val period: String, val team: String, val teamLogo: String?,
    val appearances: String?, val goals: String?, val source: String,
    val category: String, val isPeriod: Boolean,
)

data class PlayerTransfer(
    val date: String, val from: String, val to: String, val kind: String,
)

data class PlayerInjury(
    val date: String, val team: String, val reason: String,
)
