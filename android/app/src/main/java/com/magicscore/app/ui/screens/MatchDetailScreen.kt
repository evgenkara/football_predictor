package com.magicscore.app.ui.screens

import androidx.compose.foundation.clickable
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

private enum class DetailTab(val label: Int) {
    OVERVIEW(R.string.overview), EVENTS(R.string.events), STATISTICS(R.string.statistics),
    LINEUPS(R.string.lineups), STANDINGS(R.string.standings),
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
            DetailTab.OVERVIEW -> Overview(detail, onTeam)
            DetailTab.EVENTS -> Events(detail)
            DetailTab.STATISTICS -> Statistics(detail)
            DetailTab.LINEUPS -> Lineups(detail, onPlayer)
            DetailTab.STANDINGS -> detail.standings?.let { StandingsTable(it) }
        }
    }
}

@Composable private fun ScoreHeader(
    detail: MatchDetail, onTeam: (Long) -> Unit, favorites: Set<Long>, toggle: (Long) -> Unit,
) = Card(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp)) {
    Row(Modifier.fillMaxWidth().padding(18.dp), verticalAlignment = Alignment.CenterVertically) {
        TeamCell(detail.match.homeTeam.id, detail.match.homeTeam.name, favorites, onTeam, toggle, Modifier.weight(1f))
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text(
                if (detail.match.score.home != null || detail.match.score.away != null)
                    "${detail.match.score.home ?: "—"}  :  ${detail.match.score.away ?: "—"}" else "— : —",
                style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Black,
            )
            Text(if (detail.match.status == MatchStatus.Live) "LIVE" else detail.match.status.publicValue.uppercase(),
                color = if (detail.match.status == MatchStatus.Live) Color(0xFFFF5C68) else MaterialTheme.colorScheme.onSurfaceVariant)
        }
        TeamCell(detail.match.awayTeam.id, detail.match.awayTeam.name, favorites, onTeam, toggle, Modifier.weight(1f))
    }
}

@Composable private fun TeamCell(
    id: Long, name: String, favorites: Set<Long>, onTeam: (Long) -> Unit,
    toggle: (Long) -> Unit, modifier: Modifier,
) = Column(modifier, horizontalAlignment = Alignment.CenterHorizontally) {
    Text(name, Modifier.clickable { onTeam(id) }.padding(4.dp), fontWeight = FontWeight.SemiBold)
    IconButton({ toggle(id) }) {
        Icon(if (id in favorites) Icons.Default.Favorite else Icons.Outlined.FavoriteBorder,
            stringResource(if (id in favorites) R.string.remove_favorite else R.string.add_favorite),
            tint = MaterialTheme.colorScheme.primary)
    }
}

@Composable private fun Overview(detail: MatchDetail, onTeam: (Long) -> Unit) = LazyColumn(
    Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp),
) {
    detail.publicPrediction?.let { prediction ->
        item {
            Card(Modifier.fillMaxWidth()) { Column(Modifier.padding(16.dp)) {
                Text(stringResource(R.string.public_prediction), color = MaterialTheme.colorScheme.primary)
                Text(prediction.label, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                prediction.confidence?.let { Text("$it%") }
            } }
        }
    }
    if (detail.headToHead.isNotEmpty()) {
        item { Text(stringResource(R.string.h2h), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold) }
        items(detail.headToHead, key = { it.id }) { MatchCard(it) {} }
    }
}

@Composable private fun Events(detail: MatchDetail) = LazyColumn(Modifier.fillMaxSize().padding(12.dp)) {
    items(detail.events) { event ->
        event.periodHeader?.let { Text(it, Modifier.fillMaxWidth().padding(top = 12.dp), color = MaterialTheme.colorScheme.primary) }
        Row(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(event.minute, Modifier.width(52.dp), fontWeight = FontWeight.Bold)
            Text(event.icon, Modifier.width(34.dp))
            Column { Text(event.player.ifBlank { event.team }, fontWeight = FontWeight.Medium); Text(event.detail, color = MaterialTheme.colorScheme.onSurfaceVariant) }
            Spacer(Modifier.weight(1f)); event.goalScore?.let { Text(it, fontWeight = FontWeight.Bold) }
        }
    }
}

@Composable private fun Statistics(detail: MatchDetail) = LazyColumn(Modifier.fillMaxSize().padding(12.dp)) {
    items(detail.statistics, key = { it.key }) { stat ->
        Row(Modifier.fillMaxWidth().padding(vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(stat.home, Modifier.weight(1f), fontWeight = FontWeight.Bold)
            Text(stat.label, Modifier.weight(2f), color = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(stat.away, Modifier.weight(1f), fontWeight = FontWeight.Bold)
        }
    }
}

@Composable private fun Lineups(detail: MatchDetail, onPlayer: (Long) -> Unit) = LazyColumn(
    Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(12.dp),
) {
    listOfNotNull(detail.lineups?.home, detail.lineups?.away).forEach { lineup -> item(lineup.team) { LineupCard(lineup, onPlayer) } }
}

@Composable private fun LineupCard(lineup: Lineup, onPlayer: (Long) -> Unit) = Card(Modifier.fillMaxWidth()) {
    Column(Modifier.padding(16.dp)) {
        Text("${lineup.team} · ${lineup.formation}", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
        if (lineup.coach.isNotBlank()) Text("${stringResource(R.string.coach)}: ${lineup.coach}")
        Text(stringResource(R.string.starters), color = MaterialTheme.colorScheme.primary, modifier = Modifier.padding(top = 12.dp))
        lineup.starters.forEach { PlayerRow(it.number, it.name, it.position, lineup.playersHaveApiIds.then(it.id), onPlayer) }
        if (lineup.substitutes.isNotEmpty()) Text(stringResource(R.string.substitutes), color = MaterialTheme.colorScheme.primary, modifier = Modifier.padding(top = 12.dp))
        lineup.substitutes.forEach { PlayerRow(it.number, it.name, it.position, lineup.playersHaveApiIds.then(it.id), onPlayer) }
    }
}

private fun Boolean.then(value: Long?) = if (this) value else null

@Composable private fun PlayerRow(number: Int?, name: String, position: String, id: Long?, onPlayer: (Long) -> Unit) = Row(
    Modifier.fillMaxWidth().then(if (id != null) Modifier.clickable { onPlayer(id) } else Modifier).padding(vertical = 7.dp),
) { Text(number?.toString() ?: "—", Modifier.width(36.dp)); Text(name, Modifier.weight(1f)); Text(position) }

@Composable fun StandingsTable(standings: Standings) = LazyColumn(Modifier.fillMaxSize().padding(12.dp)) {
    item { Text(standings.leagueName, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold, modifier = Modifier.padding(8.dp)) }
    items(standings.rows, key = { "${it.rank ?: "unknown"}-${it.teamName}" }) { row ->
        Row(Modifier.fillMaxWidth().padding(vertical = 7.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(row.rank?.toString() ?: "—", Modifier.width(32.dp), color = if (row.highlighted) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurface)
            Text(row.teamName, Modifier.weight(1f), fontWeight = if (row.highlighted) FontWeight.Bold else FontWeight.Normal)
            Text(row.played?.toString() ?: "—", Modifier.width(34.dp))
            Text(row.goalDiff?.toString() ?: "—", Modifier.width(38.dp))
            Text(row.points?.toString() ?: "—", fontWeight = FontWeight.Bold)
        }
    }
}
