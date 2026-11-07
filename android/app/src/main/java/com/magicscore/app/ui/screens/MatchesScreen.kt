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
import androidx.compose.material.icons.filled.ChevronLeft
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.magicscore.app.R
import com.magicscore.app.domain.MatchStatus
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.domain.TournamentGroup
import com.magicscore.app.ui.matches.MatchesContentState
import com.magicscore.app.ui.matches.MatchesUiState
import java.time.ZoneId
import java.time.format.DateTimeFormatter

@Composable
fun MatchesScreen(
    state: MatchesUiState,
    liveOnly: Boolean,
    onPreviousDay: () -> Unit,
    onToday: () -> Unit,
    onNextDay: () -> Unit,
    onRetry: () -> Unit,
    onRefresh: () -> Unit,
    onMatch: (Long) -> Unit,
) {
    Column(Modifier.fillMaxSize()) {
        Header(if (liveOnly) stringResource(R.string.live) else stringResource(R.string.calendar))
        if (!liveOnly) DateBar(state, onPreviousDay, onToday, onNextDay, onRefresh)
        when (val content = state.content) {
            MatchesContentState.Loading -> Loading()
            MatchesContentState.Error -> Message(stringResource(R.string.network_error), stringResource(R.string.retry), onRetry)
            MatchesContentState.Empty -> Message(stringResource(if (liveOnly) R.string.no_live else R.string.no_matches))
            is MatchesContentState.Ready -> {
                val groups = if (liveOnly) content.groups.mapNotNull { group ->
                    group.copy(matches = group.matches.filter { it.status == MatchStatus.Live }).takeIf { it.matches.isNotEmpty() }
                } else content.groups
                if (groups.isEmpty()) Message(stringResource(R.string.no_live))
                else MatchList(groups, onMatch)
            }
        }
    }
}

@Composable private fun Header(title: String) = Row(
    Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 16.dp),
    verticalAlignment = Alignment.CenterVertically,
) {
    Text("M", color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Black)
    Spacer(Modifier.width(12.dp))
    Text(title, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
}

@Composable private fun DateBar(
    state: MatchesUiState,
    onPreviousDay: () -> Unit,
    onToday: () -> Unit,
    onNextDay: () -> Unit,
    onRefresh: () -> Unit,
) = Row(
    Modifier.fillMaxWidth().padding(horizontal = 12.dp),
    horizontalArrangement = Arrangement.SpaceBetween,
    verticalAlignment = Alignment.CenterVertically,
) {
    IconButton(onPreviousDay) { Icon(Icons.Default.ChevronLeft, null) }
    Button(onToday) { Text("${stringResource(R.string.today)} · ${state.selectedDate.format(DateTimeFormatter.ofPattern("dd MMM"))}") }
    Row {
        IconButton(onRefresh) { Icon(Icons.Default.Refresh, stringResource(R.string.refresh)) }
        IconButton(onNextDay) { Icon(Icons.Default.ChevronRight, null) }
    }
}

@Composable private fun MatchList(groups: List<TournamentGroup>, onMatch: (Long) -> Unit) = LazyColumn(
    Modifier.fillMaxSize().padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp),
) {
    groups.forEach { group ->
        item(key = "league-${group.tournament.id}") {
            Text(
                listOfNotNull(group.tournament.country, group.tournament.name).joinToString(" · "),
                Modifier.padding(top = 12.dp, bottom = 2.dp),
                color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.SemiBold,
            )
        }
        items(group.matches, key = { it.id }) { match -> MatchCard(match) { onMatch(match.id) } }
    }
}

@Composable fun MatchCard(match: MatchSummary, onClick: () -> Unit) = Card(
    Modifier.fillMaxWidth().clickable(onClick = onClick),
) {
    Row(Modifier.fillMaxWidth().padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(matchTime(match), Modifier.width(58.dp), color = if (match.status == MatchStatus.Live) Color(0xFFFF5C68) else MaterialTheme.colorScheme.onSurfaceVariant)
        Column(Modifier.weight(1f)) {
            Text(match.homeTeam.name, fontWeight = FontWeight.Medium)
            Text(match.awayTeam.name, fontWeight = FontWeight.Medium)
        }
        Column(horizontalAlignment = Alignment.End) {
            Text(match.score.home?.toString() ?: "—", fontWeight = FontWeight.Bold)
            Text(match.score.away?.toString() ?: "—", fontWeight = FontWeight.Bold)
        }
    }
}

@Composable private fun matchTime(match: MatchSummary): String = when (match.status) {
    MatchStatus.Live -> "LIVE"
    MatchStatus.Finished -> stringResource(R.string.finished)
    MatchStatus.Postponed -> stringResource(R.string.postponed)
    else -> DateTimeFormatter.ofPattern("HH:mm").withZone(ZoneId.systemDefault()).format(match.kickoff)
}

@Composable fun Loading() = Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally) { CircularProgressIndicator() }

@Composable fun Message(text: String, action: String? = null, onAction: (() -> Unit)? = null) = Column(
    Modifier.fillMaxSize().padding(32.dp), verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally,
) {
    Text(text, color = MaterialTheme.colorScheme.onSurfaceVariant)
    if (action != null && onAction != null) Button(onAction, Modifier.padding(top = 16.dp)) { Text(action) }
}
