package com.magicscore.app.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import com.magicscore.app.ui.components.TeamLogo
import com.magicscore.app.ui.components.FormationPitch
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.outlined.FavoriteBorder
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Card
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.PrimaryScrollableTabRow
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.magicscore.app.R
import com.magicscore.app.domain.Lineup
import com.magicscore.app.domain.MatchDetail
import com.magicscore.app.domain.MatchStatus
import com.magicscore.app.domain.Standings
import com.magicscore.app.ui.matchdetail.MatchDetailUiState
import com.magicscore.app.ui.formatStoredMinute
import com.magicscore.app.ui.localizedStatus

private enum class DetailTab(val label: Int) {
    OVERVIEW(R.string.overview), EVENTS(R.string.events), STATISTICS(R.string.statistics),
    LINEUPS(R.string.lineups), H2H(R.string.h2h), STANDINGS(R.string.standings),
}

@Composable
fun MatchDetailScreen(
    state: MatchDetailUiState,
    onBack: () -> Unit,
    onRetry: () -> Unit,
    onRefresh: () -> Unit,
    onTeam: (Long) -> Unit,
    onPlayer: (Long) -> Unit,
    favoriteIds: Set<Long>,
    onFavorite: (Long) -> Unit,
) {
    when (state) {
        MatchDetailUiState.Loading -> Loading()
        MatchDetailUiState.NotFound -> Message(stringResource(R.string.not_found))
        MatchDetailUiState.Error -> Message(stringResource(R.string.network_error), stringResource(R.string.retry), onRetry)
        is MatchDetailUiState.Ready -> DetailContent(state.detail, onBack, onRefresh, onTeam, onPlayer, favoriteIds, onFavorite)
    }
}

@Composable private fun DetailContent(
    detail: MatchDetail,
    onBack: () -> Unit,
    onRefresh: () -> Unit,
    onTeam: (Long) -> Unit,
    onPlayer: (Long) -> Unit,
    favoriteIds: Set<Long>,
    onFavorite: (Long) -> Unit,
) {
    val tabs = buildList {
        add(DetailTab.OVERVIEW)
        if (detail.events.isNotEmpty()) add(DetailTab.EVENTS)
        if (detail.statistics.isNotEmpty()) add(DetailTab.STATISTICS)
        if (detail.lineups != null) add(DetailTab.LINEUPS)
        add(DetailTab.H2H)
        if (detail.standings != null) add(DetailTab.STANDINGS)
    }
    var selected by remember(tabs) { mutableIntStateOf(0) }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth().padding(8.dp), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, stringResource(R.string.back)) }
            Text(detail.match.tournament.name, Modifier.weight(1f), fontWeight = FontWeight.SemiBold)
            IconButton(onRefresh) { Icon(Icons.Default.Refresh, stringResource(R.string.refresh)) }
        }
        ScoreHeader(detail, onTeam, favoriteIds, onFavorite)
        PrimaryScrollableTabRow(selectedTabIndex = selected, edgePadding = 8.dp) {
            tabs.forEachIndexed { index, tab ->
                Tab(selected == index, { selected = index }, text = { Text(stringResource(tab.label)) })
            }
        }
        when (tabs[selected]) {
            DetailTab.OVERVIEW -> Overview(detail)
            DetailTab.EVENTS -> Events(detail)
            DetailTab.STATISTICS -> Statistics(detail)
            DetailTab.LINEUPS -> Lineups(detail, onPlayer)
            DetailTab.H2H -> HeadToHead(detail)
            DetailTab.STANDINGS -> detail.standings?.let { StandingsTable(it) }
        }
    }
}

@Composable private fun ScoreHeader(
    detail: MatchDetail, onTeam: (Long) -> Unit, favorites: Set<Long>, toggle: (Long) -> Unit,
) = Card(
    modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 5.dp),
    shape = RoundedCornerShape(18.dp),
    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
    border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline.copy(alpha = 0.3f)),
) {
    Column(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 16.dp),
        horizontalAlignment = Alignment.CenterHorizontally) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            ClubHeader(detail.match.homeTeam.id, detail.match.homeTeam.name, detail.match.homeTeam.logo,
                favorites, onTeam, toggle, Modifier.weight(1f))
            Column(Modifier.width(88.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                Text("${detail.match.score.home ?: "—"} : ${detail.match.score.away ?: "—"}",
                    style = MaterialTheme.typography.headlineMedium,
                    fontWeight = FontWeight.Black, maxLines = 1)
                Text(
                    when (detail.match.status) {
                        MatchStatus.Live -> when {
                            detail.match.statusShort.equals("HT", true) -> stringResource(R.string.half_time)
                            formatStoredMinute(detail.match.statusMinute, detail.match.statusExtra) != null ->
                                formatStoredMinute(detail.match.statusMinute, detail.match.statusExtra).orEmpty()
                            else -> stringResource(R.string.live)
                        }
                        MatchStatus.Finished -> "FT"
                        else -> localizedStatus(detail.match.status)
                    },
                    style = MaterialTheme.typography.labelMedium,
                    color = if (detail.match.status == MatchStatus.Live) Color(0xFFFF667E)
                    else MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            ClubHeader(detail.match.awayTeam.id, detail.match.awayTeam.name, detail.match.awayTeam.logo,
                favorites, onTeam, toggle, Modifier.weight(1f))
        }
        Text(
            DateTimeFormatter.ofPattern("dd.MM.yyyy · HH:mm")
                .withZone(ZoneId.systemDefault()).format(detail.match.kickoff),
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(top = 5.dp),
        )
    }
}

@Composable private fun ClubHeader(
    id: Long, name: String, logo: String?, favorites: Set<Long>,
    onTeam: (Long) -> Unit, toggle: (Long) -> Unit, modifier: Modifier,
) = Column(modifier, horizontalAlignment = Alignment.CenterHorizontally) {
    TeamLogo(logo, name, 40.dp, modifier = Modifier.clickable { onTeam(id) }, teamId = id)
    Text(name, modifier = Modifier.fillMaxWidth().clickable { onTeam(id) }.padding(top = 7.dp),
        style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold,
        textAlign = TextAlign.Center, maxLines = 2, minLines = 2, overflow = TextOverflow.Ellipsis)
    IconButton(onClick = { toggle(id) }, modifier = Modifier.height(32.dp).width(38.dp)) {
        Icon(
            if (id in favorites) Icons.Default.Favorite else Icons.Outlined.FavoriteBorder,
            stringResource(if (id in favorites) R.string.remove_favorite else R.string.add_favorite),
            tint = MaterialTheme.colorScheme.primary,
        )
    }
}

@Composable private fun Overview(detail: MatchDetail) = LazyColumn(
    Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(9.dp),
) {
    val analysis = detail.analysis
    if (analysis?.accessState != "LOCKED" && analysis?.title != null) {
        item { Text(analysis.title, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold) }
        analysis.summary?.let { item { Text(it) } }
        items(analysis.sections, key = { "analysis-${it.type}-${it.title}" }) { section ->
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(section.title, color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.Bold)
                    Text(section.text)
                }
            }
        }
        analysis.conclusion?.let { item { Text(it, fontWeight = FontWeight.SemiBold) } }
        analysis.dataQualityNote?.let {
            item { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        }
    } else {
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                    Text(stringResource(R.string.match_facts), color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.Bold)
                    Text(stringResource(R.string.match_status_fact, factualStatus(detail)))
                    Text(stringResource(R.string.available_statistics_fact, detail.statistics.size))
                    Text(stringResource(R.string.available_events_fact, detail.events.size))
                    Text(
                        stringResource(when {
                            analysis?.accessState == "LOCKED" ||
                                (analysis == null && detail.accessState == "LOCKED") -> R.string.analysis_locked
                            detail.analysisLoadFailed -> R.string.analysis_load_error
                            else -> R.string.analysis_unavailable
                        }),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

@Composable private fun factualStatus(detail: MatchDetail): String = when (detail.match.status) {
    MatchStatus.Live -> when {
        detail.match.statusShort.equals("HT", true) -> stringResource(R.string.half_time)
        formatStoredMinute(detail.match.statusMinute, detail.match.statusExtra) != null ->
            formatStoredMinute(detail.match.statusMinute, detail.match.statusExtra).orEmpty()
        else -> stringResource(R.string.live)
    }
        MatchStatus.Finished -> "FT"
        else -> localizedStatus(detail.match.status)
}

@Composable private fun HeadToHead(detail: MatchDetail) = LazyColumn(
    Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(9.dp),
) {
    item { Text(stringResource(R.string.h2h), style = MaterialTheme.typography.titleMedium,
        fontWeight = FontWeight.Bold, modifier = Modifier.padding(vertical = 5.dp)) }
    if (detail.headToHead.isEmpty()) {
        item { Text(stringResource(R.string.no_h2h), color = MaterialTheme.colorScheme.onSurfaceVariant) }
    } else {
        item {
            Card(shape = RoundedCornerShape(14.dp),
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                detail.headToHead.forEachIndexed { index, match ->
                    if (index > 0) HorizontalDivider(
                        color = MaterialTheme.colorScheme.outline.copy(alpha = 0.25f),
                        thickness = 0.5.dp,
                    )
                    Row(Modifier.fillMaxWidth().heightIn(min = 62.dp)
                        .padding(horizontal = 10.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                        Column(Modifier.width(66.dp)) {
                            Text(DateTimeFormatter.ofPattern("dd.MM.yy")
                                .withZone(ZoneId.systemDefault()).format(match.kickoff),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                            if (match.status == MatchStatus.Finished)
                                Text(stringResource(R.string.finished), maxLines = 1,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                            Text(match.homeTeam.name, maxLines = 1, overflow = TextOverflow.Ellipsis,
                                style = MaterialTheme.typography.bodySmall)
                            Text(match.awayTeam.name, maxLines = 1, overflow = TextOverflow.Ellipsis,
                                style = MaterialTheme.typography.bodySmall)
                        }
                        Column(Modifier.width(25.dp), horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(5.dp)) {
                            Text(match.score.home?.toString() ?: "—", fontWeight = FontWeight.Bold)
                            Text(match.score.away?.toString() ?: "—", fontWeight = FontWeight.Bold)
                        }
                    }
                }
            }
        }
    }
}

@Composable private fun Events(detail: MatchDetail) = LazyColumn(
    Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp),
) {
    items(detail.events) { event ->
        Column {
            event.periodHeader?.let {
                Text(it, Modifier.padding(horizontal = 4.dp, vertical = 8.dp),
                    style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.primary)
            }
            val home = event.side.equals("home", ignoreCase = true)
            val away = event.side.equals("away", ignoreCase = true)
            val name = when {
                home -> detail.match.homeTeam.name
                away -> detail.match.awayTeam.name
                else -> event.team
            }
            val logo = when {
                home -> detail.match.homeTeam.logo
                away -> detail.match.awayTeam.logo
                else -> null
            }
            val logoTeamId = when {
                home -> detail.match.homeTeam.id
                away -> detail.match.awayTeam.id
                else -> null
            }
            val accent = when {
                home -> MaterialTheme.colorScheme.primary
                away -> MaterialTheme.colorScheme.secondary
                else -> MaterialTheme.colorScheme.outline
            }
            Card(
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
                shape = RoundedCornerShape(12.dp),
                border = BorderStroke(1.dp, accent.copy(alpha = 0.42f)),
            ) {
                Column(Modifier.fillMaxWidth().padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(7.dp)) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (name.isNotBlank()) TeamLogo(logo, name, 20.dp, teamId = logoTeamId)
                        Text(name, Modifier.weight(1f), color = accent,
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.SemiBold, maxLines = 1,
                            overflow = TextOverflow.Ellipsis)
                        Text(event.minute, style = MaterialTheme.typography.labelLarge,
                            fontWeight = FontWeight.Bold)
                    }
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(9.dp)) {
                        Text(event.icon, Modifier.width(27.dp))
                        Column(Modifier.weight(1f)) {
                            Text(event.player.ifBlank { name }, fontWeight = FontWeight.SemiBold,
                                maxLines = 2)
                            val description = localizedEventDetail(event.kind, event.detail)
                            if (description.isNotBlank()) {
                                Text(description, style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                        event.goalScore?.let { Text(it, fontWeight = FontWeight.Bold) }
                    }
                }
            }
        }
    }
}

@Composable private fun localizedEventDetail(kind: String, raw: String): String {
    val value = raw.trim().lowercase(java.util.Locale.ROOT)
    return when {
        value.contains("yellow card") || kind == "yellow-card" ->
            stringResource(R.string.event_yellow_card)
        value.contains("red card") || kind == "red-card" ->
            stringResource(R.string.event_red_card)
        value.contains("substitution") || kind == "substitution" ->
            stringResource(R.string.event_substitution)
        value == "goal" || kind == "goal" ->
            stringResource(R.string.event_goal)
        else -> raw
    }
}

@Composable private fun Statistics(detail: MatchDetail) = LazyColumn(
    Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(5.dp),
) {
    items(detail.statistics, key = { it.key }) { stat ->
        Column(Modifier.fillMaxWidth().padding(vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(9.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text(stat.home, Modifier.width(60.dp), fontWeight = FontWeight.Bold,
                    style = MaterialTheme.typography.bodyMedium, maxLines = 1)
                Text(stat.label, Modifier.weight(1f).padding(horizontal = 5.dp),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    textAlign = TextAlign.Center, maxLines = 2, overflow = TextOverflow.Ellipsis)
                Text(stat.away, Modifier.width(60.dp), fontWeight = FontWeight.Bold,
                    style = MaterialTheme.typography.bodyMedium, maxLines = 1,
                    textAlign = TextAlign.End)
            }
            val home = stat.homeShare
            val away = stat.awayShare
            if (home != null && away != null && home.isFinite() && away.isFinite() &&
                home >= 0f && away >= 0f && home + away > 0f
            ) {
                val ratio = (home / (home + away)).coerceIn(0.001f, 0.999f)
                Row(Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(6.dp)),
                    horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                    Box(Modifier.weight(ratio).fillMaxSize()
                        .background(MaterialTheme.colorScheme.primary))
                    Box(Modifier.weight(1f - ratio).fillMaxSize()
                        .background(MaterialTheme.colorScheme.secondary))
                }
            }
        }
    }
}

@Composable private fun Lineups(detail: MatchDetail, onPlayer: (Long) -> Unit) = LazyColumn(
    Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(12.dp),
) {
    val home = detail.lineups?.home
    val away = detail.lineups?.away
    val hasPositions = listOfNotNull(home, away).any { lineup ->
        lineup.starters.any { it.pitchX != null && it.pitchY != null }
    }
    if (hasPositions) {
        item("combined-pitch") {
            FormationPitch(home, away, onPlayer)
        }
    }
    listOfNotNull(home, away).forEach { lineup ->
        item(lineup.team) { LineupCard(lineup, onPlayer) }
    }
}

@Composable private fun LineupCard(lineup: Lineup, onPlayer: (Long) -> Unit) = Card(
    Modifier.fillMaxWidth(),
    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
    shape = RoundedCornerShape(13.dp),
) {
    Column(Modifier.padding(16.dp)) {
        Text("${lineup.team} · ${lineup.formation}", style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.Bold)
        if (lineup.coach.isNotBlank()) Text("${stringResource(R.string.coach)}: ${lineup.coach}")
        Text(stringResource(R.string.starters), color = MaterialTheme.colorScheme.primary,
            modifier = Modifier.padding(top = 12.dp))
        lineup.starters.forEach { PlayerRow(it.number, it.name, it.position, lineup.playersHaveApiIds.then(it.id), onPlayer) }
        if (lineup.substitutes.isNotEmpty()) {
            Text(stringResource(R.string.substitutes), color = MaterialTheme.colorScheme.primary,
                modifier = Modifier.padding(top = 12.dp))
        }
        lineup.substitutes.forEach { PlayerRow(it.number, it.name, it.position, lineup.playersHaveApiIds.then(it.id), onPlayer) }
    }
}

private fun Boolean.then(value: Long?) = if (this) value else null

@Composable private fun PlayerRow(number: Int?, name: String, position: String, id: Long?, onPlayer: (Long) -> Unit) = Row(
    Modifier.fillMaxWidth().then(if (id != null) Modifier.clickable { onPlayer(id) } else Modifier).padding(vertical = 7.dp),
) { Text(number?.toString() ?: "—", Modifier.width(36.dp)); Text(name, Modifier.weight(1f)); Text(position) }

@Composable fun StandingsTable(standings: Standings) = LazyColumn(
    Modifier.fillMaxSize().padding(12.dp),
) {
    item {
        Text(standings.leagueName, style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.Bold, modifier = Modifier.padding(vertical = 12.dp))
    }
    val groups = standings.groups.takeIf { it.isNotEmpty() }
        ?: listOf(com.magicscore.app.domain.StandingGroup("", "", standings.rows))
    groups.forEach { group ->
        if (group.label.isNotBlank()) item(key = "group-${group.key}") {
            Text(group.label, style = MaterialTheme.typography.titleSmall,
                color = MaterialTheme.colorScheme.primary,
                fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 14.dp, bottom = 5.dp))
        }
        item(key = "header-${group.key}") {
        Row(Modifier.fillMaxWidth().padding(horizontal = 5.dp, vertical = 9.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(5.dp)) {
            Text("#", Modifier.width(25.dp), style = MaterialTheme.typography.labelSmall)
            Text(stringResource(R.string.standings_team), Modifier.weight(1f),
                style = MaterialTheme.typography.labelSmall)
            TableCell(stringResource(R.string.standings_played), 32)
            TableCell(stringResource(R.string.standings_goal_diff), 34)
            TableCell(stringResource(R.string.standings_points), 32, true)
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outline.copy(alpha = 0.5f))
        }
        items(group.rows, key = { "${group.key}-${it.rank ?: "x"}-${it.teamId ?: it.teamName}" }) { row ->
        Row(Modifier.fillMaxWidth()
            .background(if (row.highlighted) MaterialTheme.colorScheme.primary.copy(alpha = 0.10f)
                else Color.Transparent)
            .padding(horizontal = 5.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(5.dp)) {
            Text(row.rank?.toString() ?: "—", Modifier.width(25.dp),
                color = if (row.highlighted) MaterialTheme.colorScheme.primary
                else MaterialTheme.colorScheme.onSurfaceVariant,
                style = MaterialTheme.typography.bodySmall)
            TeamLogo(row.teamLogo, row.teamName, 24.dp, teamId = row.teamId)
            Text(row.teamName, Modifier.weight(1f),
                style = MaterialTheme.typography.bodySmall,
                fontWeight = if (row.highlighted) FontWeight.Bold else FontWeight.Medium,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
            TableCell(row.played?.toString() ?: "—", 32)
            TableCell(row.goalDiff?.toString() ?: "—", 34)
            TableCell(row.points?.toString() ?: "—", 32, true)
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outline.copy(alpha = 0.2f),
            thickness = 0.5.dp)
        }
    }
}

@Composable private fun TableCell(value: String, width: Int, bold: Boolean = false) {
    Text(value, Modifier.width(width.dp), textAlign = TextAlign.End, maxLines = 1,
        style = MaterialTheme.typography.labelMedium,
        fontWeight = if (bold) FontWeight.Bold else FontWeight.Normal)
}
