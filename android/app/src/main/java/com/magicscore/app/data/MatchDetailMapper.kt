package com.magicscore.app.data

import com.magicscore.app.data.remote.LineupDto
import com.magicscore.app.data.remote.LineupPlayerDto
import com.magicscore.app.data.remote.MatchDetailDto
import com.magicscore.app.data.remote.MatchAnalysisDto
import com.magicscore.app.data.remote.PlayerDetailDto
import com.magicscore.app.data.remote.TeamDetailDto
import com.magicscore.app.domain.Lineup
import com.magicscore.app.domain.LineupPlayer
import com.magicscore.app.domain.Lineups
import com.magicscore.app.domain.MatchDetail
import com.magicscore.app.domain.MatchAnalysis
import com.magicscore.app.domain.AnalysisSection
import com.magicscore.app.domain.MatchEvent
import com.magicscore.app.domain.MatchStatistic
import com.magicscore.app.domain.PlayerDetail
import com.magicscore.app.domain.PlayerSeason
import com.magicscore.app.domain.PlayerCareer
import com.magicscore.app.domain.PlayerTransfer
import com.magicscore.app.domain.PlayerInjury
import com.magicscore.app.domain.PublicPrediction
import com.magicscore.app.domain.TeamDetail
import com.magicscore.app.domain.TeamSummary
import com.magicscore.app.domain.TeamSquadPlayer
import com.magicscore.app.domain.TournamentSummary
import com.magicscore.app.domain.CompetitionDetail
import com.magicscore.app.data.remote.CompetitionDetailDto
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonPrimitive

internal fun MatchDetailDto.toDomain(): MatchDetail {
    require(schemaVersion == 1) { "Unsupported match detail schema." }
    val matchDomain = match.toDomain()
    val predictionAllowed = access.state != "LOCKED"
    return MatchDetail(
        match = matchDomain,
        generatedAt = generatedAt,
        accessState = access.state,
        statistics = sections.statistics.map {
            MatchStatistic(it.key, it.label, it.home.display(), it.away.display(),
                it.homeShare?.toFloat(), it.awayShare?.toFloat())
        },
        events = sections.events.map {
            MatchEvent(it.minute, it.side, it.icon, it.kind, it.detail, it.player,
                it.assist, it.team, it.periodHeader, it.goalScore)
        },
        lineups = sections.lineups?.let {
            Lineups(it.home?.toDomain(), it.away?.toDomain())
        }?.takeIf { it.home != null || it.away != null },
        headToHead = sections.h2h.map {
            com.magicscore.app.data.remote.MatchDto(
                id = it.id, kickoff = it.kickoff, status = it.status,
                home = it.home, away = it.away, score = it.score,
                league = match.league,
            ).toDomain()
        },
        standings = sections.standings?.toDomain()?.takeIf { it.rows.isNotEmpty() },
        publicPrediction = if (predictionAllowed) prediction?.let {
            PublicPrediction(
                label = it.string("prediction_label") ?: it.string("label") ?: "",
                confidence = it["confidence"]?.jsonPrimitive?.intOrNull,
            )
        }?.takeIf { it.label.isNotBlank() } else null,
    )
}

private fun LineupDto.toDomain() = Lineup(
    team, formation, coach, apiPlayerIds,
    start.map { starter ->
        val positioned = pitchPlayers.firstOrNull { pitch ->
            (starter.id != null && starter.id == pitch.id) ||
                (starter.id == null && starter.name == pitch.name)
        }
        starter.toDomain(positioned?.pitchX, positioned?.pitchY)
    },
    subs.map { it.toDomain() },
)
private fun LineupPlayerDto.toDomain(x: Float? = pitchX, y: Float? = pitchY) = LineupPlayer(
    id, name, number, pos, photo, nationalityFlag, x, y,
)

internal fun MatchAnalysisDto.toDomain() = MatchAnalysis(
    accessState = access.state,
    title = narrative?.title,
    summary = narrative?.summary,
    sections = narrative?.sections.orEmpty()
        .filterNot { it.type == "h2h" }
        .map { AnalysisSection(it.type, it.title, it.text) },
    conclusion = narrative?.conclusion,
    dataQualityNote = narrative?.dataQualityNote,
)

internal fun TeamDetailDto.toDomain() = TeamDetail(
    team = TeamSummary(team.id, team.displayName, team.logo),
    country = team.country,
    league = league?.let {
        TournamentSummary(it.id, it.displayName, it.countryName ?: it.country, it.countryCode, it.logo, it.apiFootballId)
    },
    recentMatches = recentMatches.map { it.toDomain() },
    upcomingMatches = upcomingMatches.map { it.toDomain() },
    squad = squad.map {
        TeamSquadPlayer(it.apiPlayerId, it.name, it.number, it.position, it.photo, it.nationality)
    },
    standings = standings?.toDomain()?.takeIf { it.rows.isNotEmpty() },
)

internal fun CompetitionDetailDto.toDomain() = CompetitionDetail(
    competition = TournamentSummary(
        competition.id, competition.displayName,
        competition.countryName ?: competition.country, competition.countryCode,
        competition.logo, competition.apiFootballId,
    ),
    recentMatches = recentMatches.map { it.toDomain() },
    upcomingMatches = upcomingMatches.map { it.toDomain() },
)

internal fun PlayerDetailDto.toDomain(): PlayerDetail {
    val id = player.long("id") ?: throw IllegalArgumentException("Player ID is missing.")
    val seasons = statistics.mapNotNull { stat ->
        val team = stat.string("team").orEmpty()
        val league = stat.string("league").orEmpty()
        if (team.isBlank() && league.isBlank()) null else PlayerSeason(
            year = stat.string("season"),
            team = team,
            league = league,
            appearances = stat.string("appearances"),
            goals = stat.string("goals"),
            assists = stat.string("assists"),
            minutes = stat.string("minutes"),
            rating = stat.string("rating"),
            saves = stat.string("saves"),
        )
    }
    val careerItems = (careerTable as? JsonObject)?.let { table ->
        listOf("clubs", "national", "unclassified").flatMap { category ->
            (table[category] as? JsonArray).orEmpty().mapNotNull { element ->
                val row = element as? JsonObject ?: return@mapNotNull null
                val team = row.string("team").orEmpty()
                if (team.isBlank()) return@mapNotNull null
                PlayerCareer(
                    period = row.string("period") ?: row.string("season") ?: "—",
                    team = team,
                    teamLogo = row.string("team_logo"),
                    appearances = row.string("appearances"),
                    goals = row.string("goals"),
                    source = row.string("source").orEmpty(),
                    category = category,
                    isPeriod = row.string("is_period") == "true",
                )
            }
        }
    }.orEmpty()
    return PlayerDetail(
        id = id,
        name = player.string("name")
            ?: listOfNotNull(player.string("firstname"), player.string("lastname")).joinToString(" "),
        photo = player.string("photo"),
        nationality = player.string("nationality"),
        age = player["age"]?.display(),
        facts = emptyList(),
        position = player.string("position"),
        shirtNumber = player.string("number"),
        birthDate = player.string("birth_date"),
        height = player.string("height"),
        weight = player.string("weight"),
        statisticsBySeason = seasons,
        career = careerItems,
        transfers = transfers.mapNotNull { row ->
            val from = row.string("from_team").orEmpty()
            val to = row.string("to_team").orEmpty()
            if (from.isBlank() && to.isBlank()) null else PlayerTransfer(
                date = row.string("date_display") ?: row.string("date") ?: "—",
                from = from,
                to = to,
                kind = row.string("type").orEmpty(),
            )
        },
        injuries = injuryReports.mapNotNull { row ->
            val reason = row.string("reason").orEmpty()
            if (reason.isBlank()) null else PlayerInjury(
                date = row.string("date_display") ?: row.string("date") ?: "—",
                team = row.string("team").orEmpty(),
                reason = reason,
            )
        },
    )
}

private fun JsonElement.display(): String = when (this) {
    JsonNull -> "—"
    is JsonPrimitive -> contentOrNull ?: "—"
    else -> toString()
}
private fun JsonObject.string(key: String) = this[key]?.jsonPrimitive?.contentOrNull
private fun JsonObject.long(key: String) = string(key)?.toLongOrNull()
