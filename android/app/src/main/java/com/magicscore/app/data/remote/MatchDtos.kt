package com.magicscore.app.data.remote

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject

@Serializable data class SearchDto(
    @SerialName("schema_version") val schemaVersion: Int,
    val query: String,
    val results: List<SearchResultDto> = emptyList(),
)

@Serializable data class SearchResultDto(
    val type: String,
    val id: Long,
    val name: String,
    @SerialName("display_name") val displayName: String = name,
    val logo: String? = null,
    val photo: String? = null,
    val subtitle: String? = null,
    @SerialName("country_name") val countryName: String? = null,
)

@Serializable data class HomeDto(
    @SerialName("schema_version") val schemaVersion: Int,
    @SerialName("generated_at") val generatedAt: String,
    val date: String,
    val leagues: List<LeagueGroupDto>,
)

@Serializable data class LeagueGroupDto(
    val id: Long,
    val name: String,
    @SerialName("display_name") val displayName: String = name,
    val country: String? = null,
    @SerialName("country_name") val countryName: String? = null,
    @SerialName("country_code") val countryCode: String? = null,
    val logo: String? = null,
    @SerialName("api_football_id") val apiFootballId: Int? = null,
    val matches: List<MatchDto>,
)

@Serializable data class MatchDto(
    val id: Long,
    @SerialName("fixture_id") val fixtureId: String? = null,
    val kickoff: String,
    val status: String,
    @SerialName("status_short") val statusShort: String? = null,
    @SerialName("status_minute") val statusMinute: Int? = null,
    @SerialName("status_extra") val statusExtra: Int? = null,
    val home: TeamDto,
    val away: TeamDto,
    val score: ScoreDto,
    val league: LeagueDto? = null,
)

@Serializable data class TeamDto(
    val id: Long,
    val name: String,
    @SerialName("display_name") val displayName: String = name,
    val logo: String? = null,
)

@Serializable data class LeagueDto(
    val id: Long,
    val name: String,
    @SerialName("display_name") val displayName: String = name,
    val country: String? = null,
    @SerialName("country_name") val countryName: String? = null,
    @SerialName("country_code") val countryCode: String? = null,
    val logo: String? = null,
    @SerialName("api_football_id") val apiFootballId: Int? = null,
)

@Serializable data class ScoreDto(val home: Int? = null, val away: Int? = null)

@Serializable data class MatchDetailDto(
    @SerialName("schema_version") val schemaVersion: Int,
    @SerialName("generated_at") val generatedAt: String,
    val match: MatchDto,
    val prediction: JsonObject? = null,
    @SerialName("official_pick") val officialPick: JsonObject? = null,
    val sections: MatchSectionsDto,
    val access: AccessDto,
)

@Serializable data class AccessDto(val state: String)

@Serializable data class MatchSectionsDto(
    val statistics: List<StatisticDto> = emptyList(),
    val events: List<EventDto> = emptyList(),
    val lineups: LineupsDto? = null,
    val h2h: List<HeadToHeadDto> = emptyList(),
    val standings: StandingsDto? = null,
)

@Serializable data class StatisticDto(
    val key: String,
    val label: String,
    val home: JsonElement,
    val away: JsonElement,
    @SerialName("home_share") val homeShare: Double? = null,
    @SerialName("away_share") val awayShare: Double? = null,
)

@Serializable data class EventDto(
    val minute: String,
    val side: String,
    val icon: String = "•",
    val kind: String = "other",
    val type: String = "",
    val detail: String = "",
    val comments: String = "",
    val player: String = "",
    val assist: String = "",
    val team: String = "",
    @SerialName("period_header") val periodHeader: String? = null,
    @SerialName("period_score") val periodScore: String? = null,
    @SerialName("goal_score") val goalScore: String? = null,
)

@Serializable data class LineupsDto(val home: LineupDto? = null, val away: LineupDto? = null)

@Serializable data class LineupDto(
    val team: String = "",
    val formation: String = "",
    val coach: String = "",
    @SerialName("api_player_ids") val apiPlayerIds: Boolean = false,
    val start: List<LineupPlayerDto> = emptyList(),
    @SerialName("pitch_players") val pitchPlayers: List<LineupPlayerDto> = emptyList(),
    val subs: List<LineupPlayerDto> = emptyList(),
)

@Serializable data class LineupPlayerDto(
    val id: Long? = null,
    val name: String,
    val number: Int? = null,
    val pos: String = "",
    val photo: String? = null,
    val nationality: String = "",
    @SerialName("nationality_flag") val nationalityFlag: String = "",
    @SerialName("pitch_x") val pitchX: Float? = null,
    @SerialName("pitch_y") val pitchY: Float? = null,
)

@Serializable data class HeadToHeadDto(
    val id: Long,
    val kickoff: String,
    val status: String,
    val home: TeamDto,
    val away: TeamDto,
    val score: ScoreDto,
)

@Serializable data class StandingsDto(
    val rows: List<StandingRowDto> = emptyList(),
    @SerialName("display_groups") val displayGroups: List<StandingGroupDto> = emptyList(),
    @SerialName("league_name") val leagueName: String = "",
    val group: String = "",
)

@Serializable data class StandingGroupDto(
    val key: String = "",
    val label: String = "",
    val rows: List<StandingRowDto> = emptyList(),
)

@Serializable data class StandingRowDto(
    val rank: Int? = null,
    @SerialName("team_id") val teamId: Long? = null,
    @SerialName("team_name") val teamName: String = "",
    @SerialName("team_display_name") val teamDisplayName: String = teamName,
    val points: Int? = null,
    val played: Int? = null,
    val win: Int? = null,
    val draw: Int? = null,
    val lose: Int? = null,
    @SerialName("goal_diff") val goalDiff: Int? = null,
    @SerialName("is_match_team") val isMatchTeam: Boolean = false,
    @SerialName("team_logo") val teamLogo: String? = null,
)

@Serializable data class MatchAnalysisDto(
    val access: AccessDto,
    val narrative: AnalysisNarrativeDto? = null,
)

@Serializable data class AnalysisNarrativeDto(
    val title: String,
    val summary: String,
    val sections: List<AnalysisSectionDto> = emptyList(),
    val conclusion: String,
    @SerialName("data_quality_note") val dataQualityNote: String? = null,
)

@Serializable data class AnalysisSectionDto(
    val type: String = "",
    val title: String,
    val text: String,
)

@Serializable data class TeamDetailDto(
    @SerialName("schema_version") val schemaVersion: Int,
    val team: TeamProfileDto,
    val league: LeagueDto? = null,
    @SerialName("recent_matches") val recentMatches: List<MatchDto> = emptyList(),
    @SerialName("upcoming_matches") val upcomingMatches: List<MatchDto> = emptyList(),
    val squad: List<TeamSquadPlayerDto> = emptyList(),
    val standings: StandingsDto? = null,
)

@Serializable data class CompetitionDetailDto(
    @SerialName("schema_version") val schemaVersion: Int,
    val competition: LeagueDto,
    @SerialName("recent_matches") val recentMatches: List<MatchDto> = emptyList(),
    @SerialName("upcoming_matches") val upcomingMatches: List<MatchDto> = emptyList(),
)

@Serializable data class TeamSquadPlayerDto(
    @SerialName("api_player_id") val apiPlayerId: Long? = null,
    val name: String,
    val number: Int? = null,
    val position: String = "",
    val photo: String? = null,
    val nationality: String = "",
)

@Serializable data class TeamProfileDto(
    val id: Long,
    val name: String,
    @SerialName("display_name") val displayName: String = name,
    val logo: String? = null,
    val country: String? = null,
    val stadium: JsonObject? = null,
)

@Serializable data class PlayerDetailDto(
    @SerialName("schema_version") val schemaVersion: Int,
    val player: JsonObject,
    val statistics: List<JsonObject> = emptyList(),
    // Current API returns an object with club/national groups; the profile
    // screen does not consume it yet, but it must not break deserialization.
    @SerialName("career_table") val careerTable: JsonElement? = null,
    val transfers: List<JsonObject> = emptyList(),
    @SerialName("injury_reports") val injuryReports: List<JsonObject> = emptyList(),
)
