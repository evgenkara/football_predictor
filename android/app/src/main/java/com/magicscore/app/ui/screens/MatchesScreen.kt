package com.magicscore.app.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ChevronLeft
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.outlined.StarBorder
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.magicscore.app.R
import com.magicscore.app.data.supportedLeagueId
import com.magicscore.app.data.isFavouriteTournament
import com.magicscore.app.data.favouriteLeagueOrder
import com.magicscore.app.domain.MatchStatus
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.domain.TournamentGroup
import com.magicscore.app.domain.TournamentSummary
import com.magicscore.app.ui.components.TeamLogo
import com.magicscore.app.ui.matches.MatchesContentState
import com.magicscore.app.ui.matches.MatchesUiState
import com.magicscore.app.ui.formatStoredMinute
import com.magicscore.app.ui.localizedStatus
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import androidx.compose.ui.platform.LocalConfiguration

private val LiveRed = Color(0xFFFF667E)

@Composable
fun MatchesScreen(
    state: MatchesUiState,
    liveOnly: Boolean,
    onPreviousDay: () -> Unit,
    onToday: () -> Unit,
    onNextDay: () -> Unit,
    onSelectDate: (LocalDate) -> Unit,
    onRetry: () -> Unit,
    onRefresh: () -> Unit,
    onMenu: () -> Unit,
    onSearch: () -> Unit,
    onMatch: (Long) -> Unit,
    favoriteLeagueIds: Set<Int>,
    favoriteTournamentIds: Set<Long>,
    expandedTournamentIds: Set<Long>,
    touchedTournamentIds: Set<Long>,
    onToggleLeague: (Int) -> Unit,
    onToggleTournament: (TournamentSummary) -> Unit,
    onSetExpanded: (Long, Boolean) -> Unit,
    favoriteHintPending: Boolean,
    onDismissFavoriteHint: () -> Unit,
) {
    Column(Modifier.fillMaxSize()) {
        Header(if (liveOnly) stringResource(R.string.live) else "", onMenu, onSearch, onRefresh)
        if (!liveOnly) WeekPicker(state.selectedDate, onPreviousDay, onToday, onNextDay, onSelectDate)
        when (val content = state.content) {
            MatchesContentState.Loading -> Loading()
            MatchesContentState.Error -> Message(
                stringResource(R.string.network_error), stringResource(R.string.retry), onRetry,
            )
            MatchesContentState.Empty -> {
                if (!liveOnly) MatchCounters(emptyList())
                Message(stringResource(if (liveOnly) R.string.no_live else R.string.no_matches))
            }
            is MatchesContentState.Ready -> {
                val filtered = if (liveOnly) content.groups.mapNotNull { group ->
                    group.copy(matches = group.matches.filter { it.status == MatchStatus.Live })
                        .takeIf { it.matches.isNotEmpty() }
                } else content.groups
                val groups = filtered.sortedWith(
                    compareBy<TournamentGroup> {
                        favouriteLeagueOrder(it.tournament, favoriteLeagueIds, favoriteTournamentIds)
                    }.thenBy { it.tournament.country.orEmpty() }
                        .thenBy { it.tournament.name },
                )
                if (groups.isEmpty()) {
                    Message(stringResource(if (liveOnly) R.string.no_live else R.string.no_matches))
                } else {
                    LazyColumn(
                        Modifier.fillMaxSize(),
                        contentPadding = androidx.compose.foundation.layout.PaddingValues(
                            start = 12.dp, end = 12.dp, top = 6.dp, bottom = 20.dp,
                        ),
                        verticalArrangement = Arrangement.spacedBy(14.dp),
                    ) {
                        if (!liveOnly) item(key = "date-summary") {
                            MatchCounters(content.groups)
                        }
                        if (!liveOnly && favoriteHintPending) item(key = "favorite-hint") {
                            Surface(shape = RoundedCornerShape(12.dp),
                                color = MaterialTheme.colorScheme.primaryContainer,
                                onClick = onDismissFavoriteHint) {
                                Text(stringResource(R.string.favorite_hint), Modifier.padding(12.dp),
                                    style = MaterialTheme.typography.bodySmall)
                            }
                        }
                        if (liveOnly) item(key = "live-count") {
                            Text(
                                stringResource(R.string.live_matches_count, groups.sumOf { it.matches.size }),
                                color = LiveRed, style = MaterialTheme.typography.labelLarge,
                                modifier = Modifier.padding(horizontal = 4.dp, vertical = 4.dp),
                            )
                        }
                        val favoriteGroups = groups.filter { isFavouriteTournament(
                            it.tournament, favoriteLeagueIds, favoriteTournamentIds) }
                        val otherGroups = groups.filterNot { it in favoriteGroups }
                        items(favoriteGroups, key = { "league-${it.tournament.id}" }) { group ->
                            val favorite = isFavouriteTournament(
                                group.tournament, favoriteLeagueIds, favoriteTournamentIds,
                            )
                            val expanded = if (group.tournament.id in touchedTournamentIds) {
                                group.tournament.id in expandedTournamentIds
                            } else favorite
                            TournamentMatches(
                                group, expanded, favorite, onMatch,
                                { onSetExpanded(group.tournament.id, !expanded) },
                                {
                                    val providerId = supportedLeagueId(group.tournament)
                                    if (providerId != null) onToggleLeague(providerId)
                                    else onToggleTournament(group.tournament)
                                },
                            )
                        }
                        if (otherGroups.isNotEmpty()) item(key = "other-tournaments") {
                            Text(stringResource(R.string.other_tournaments),
                                style = MaterialTheme.typography.titleMedium,
                                fontWeight = FontWeight.Bold,
                                modifier = Modifier.padding(top = 6.dp, start = 4.dp))
                        }
                        items(otherGroups, key = { "league-${it.tournament.id}" }) { group ->
                            val expanded = if (group.tournament.id in touchedTournamentIds) {
                                group.tournament.id in expandedTournamentIds
                            } else false
                            TournamentMatches(
                                group, expanded, false, onMatch,
                                { onSetExpanded(group.tournament.id, !expanded) },
                                {
                                    val providerId = supportedLeagueId(group.tournament)
                                    if (providerId != null) onToggleLeague(providerId)
                                    else onToggleTournament(group.tournament)
                                },
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun MatchCounters(groups: List<TournamentGroup>) {
    val matches = groups.flatMap { it.matches }
    val live = matches.count { it.status == MatchStatus.Live }
    val finished = matches.count {
        it.status == MatchStatus.Finished ||
            it.status == MatchStatus.Awarded || it.status == MatchStatus.Walkover
    }
    Row(
        Modifier.fillMaxWidth().padding(vertical = 3.dp),
        horizontalArrangement = Arrangement.spacedBy(7.dp),
    ) {
        CounterChip(stringResource(R.string.matches_total), matches.size, Modifier.weight(1f))
        CounterChip(stringResource(R.string.live), live, Modifier.weight(1f), LiveRed)
        CounterChip(stringResource(R.string.matches_finished), finished, Modifier.weight(1f))
    }
}

@Composable
private fun CounterChip(label: String, count: Int, modifier: Modifier, accent: Color? = null) {
    Surface(
        modifier = modifier, shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surface,
    ) {
        Column(Modifier.padding(vertical = 10.dp),
            horizontalAlignment = Alignment.CenterHorizontally) {
            Text(count.toString(), style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.Bold, color = accent ?: MaterialTheme.colorScheme.onSurface)
            Text(label, style = MaterialTheme.typography.labelSmall,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable private fun Header(
    title: String, onMenu: () -> Unit, onSearch: () -> Unit, onRefresh: () -> Unit,
) = Row(
    Modifier.fillMaxWidth().padding(start = 4.dp, end = 4.dp, top = 6.dp, bottom = 2.dp),
    verticalAlignment = Alignment.CenterVertically,
) {
    IconButton(onMenu) { Icon(Icons.Default.Menu, stringResource(R.string.menu)) }
    Text(title, Modifier.weight(1f), style = MaterialTheme.typography.titleMedium,
        fontWeight = FontWeight.Bold)
    IconButton(onSearch) { Icon(Icons.Default.Search, stringResource(R.string.search)) }
    IconButton(onRefresh) { Icon(Icons.Default.Refresh, stringResource(R.string.refresh)) }
}

@Composable
private fun WeekPicker(
    selected: LocalDate,
    onPreviousDay: () -> Unit,
    onToday: () -> Unit,
    onNextDay: () -> Unit,
    onSelectDate: (LocalDate) -> Unit,
) {
    val locale = LocalConfiguration.current.locales[0]
    Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onPreviousDay) {
                Icon(Icons.Default.ChevronLeft, stringResource(R.string.previous_day))
            }
            Text(
                selected.format(DateTimeFormatter.ofPattern("LLLL yyyy", locale)),
                Modifier.weight(1f),
                style = MaterialTheme.typography.titleSmall, textAlign = TextAlign.Center,
                fontWeight = FontWeight.SemiBold,
            )
            TextButton(onToday) { Text(stringResource(R.string.today)) }
            IconButton(onNextDay) {
                Icon(Icons.Default.ChevronRight, stringResource(R.string.next_day))
            }
        }
        BoxWithConstraints(Modifier.fillMaxWidth()) {
            val radius = if (maxWidth < 350.dp) 2 else 3
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                for (offset in -radius..radius) {
                    val date = selected.plusDays(offset.toLong())
                    val active = date == selected
                    Surface(
                        onClick = { onSelectDate(date) },
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(11.dp),
                        color = if (active) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.surface,
                        contentColor = if (active) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurface,
                    ) {
                        Column(Modifier.padding(vertical = 9.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                            Text(
                                date.format(DateTimeFormatter.ofPattern("EE", locale)).uppercase(locale),
                                style = MaterialTheme.typography.labelSmall, maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                date.dayOfMonth.toString(),
                                style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable private fun TournamentMatches(
    group: TournamentGroup,
    expanded: Boolean,
    favorite: Boolean,
    onMatch: (Long) -> Unit,
    onToggleExpanded: () -> Unit,
    onToggleFavorite: () -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(7.dp)) {
        Row(
            Modifier.fillMaxWidth().clickable(onClick = onToggleExpanded).padding(horizontal = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(9.dp),
        ) {
            TeamLogo(group.tournament.logo, group.tournament.name, 24.dp)
            Column(Modifier.weight(1f)) {
                Text(
                    group.tournament.name, style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold, maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                group.tournament.country?.takeIf { it.isNotBlank() }?.let {
                    Text(
                        it, color = MaterialTheme.colorScheme.onSurfaceVariant,
                        style = MaterialTheme.typography.labelSmall, maxLines = 1,
                    )
                }
            }
            Text(
                group.matches.size.toString(), color = MaterialTheme.colorScheme.onSurfaceVariant,
                style = MaterialTheme.typography.labelSmall,
            )
            IconButton(onClick = onToggleFavorite) {
                Icon(
                    if (favorite) Icons.Default.Star else Icons.Outlined.StarBorder,
                    stringResource(if (favorite) R.string.remove_favorite else R.string.add_favorite),
                    tint = if (favorite) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Icon(
                if (expanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                stringResource(if (expanded) R.string.collapse else R.string.expand),
            )
        }
        if (expanded) Card(
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            shape = RoundedCornerShape(16.dp),
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline.copy(alpha = 0.28f)),
        ) {
            group.matches.forEachIndexed { index, match ->
                if (index > 0) HorizontalDivider(
                    color = MaterialTheme.colorScheme.outline.copy(alpha = 0.25f),
                    thickness = 0.5.dp,
                )
                MatchRow(match) { onMatch(match.id) }
            }
        }
    }
}

@Composable private fun MatchRow(match: MatchSummary, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 72.dp).clickable(onClick = onClick)
            .padding(horizontal = 11.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            matchTime(match), Modifier.width(48.dp),
            style = MaterialTheme.typography.labelMedium,
            color = if (match.status == MatchStatus.Live) LiveRed
                else MaterialTheme.colorScheme.onSurfaceVariant,
            textAlign = TextAlign.Center, maxLines = 2,
        )
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            TeamLine(match.homeTeam.logo, match.homeTeam.name, match.homeTeam.id)
            TeamLine(match.awayTeam.logo, match.awayTeam.name, match.awayTeam.id)
        }
        Column(
            Modifier.width(26.dp), horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(match.score.home?.toString() ?: "—", fontWeight = FontWeight.Bold)
            Text(match.score.away?.toString() ?: "—", fontWeight = FontWeight.Bold)
        }
    }
}

@Composable private fun TeamLine(logo: String?, name: String, teamId: Long) = Row(
    verticalAlignment = Alignment.CenterVertically,
    horizontalArrangement = Arrangement.spacedBy(9.dp),
) {
    TeamLogo(logo, name, 21.dp, teamId = teamId)
    Text(
        name, Modifier.weight(1f),
        style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium,
        maxLines = 1, overflow = TextOverflow.Ellipsis,
    )
}

/** Reused by team profiles: no dead click targets or oversized match cards. */
@Composable fun MatchCard(match: MatchSummary, onClick: () -> Unit) = Card(
    Modifier.fillMaxWidth(),
    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
    shape = RoundedCornerShape(14.dp),
) { MatchRow(match, onClick) }

@Composable private fun matchTime(match: MatchSummary): String = when (match.status) {
    MatchStatus.Live -> when {
        match.statusShort.equals("HT", ignoreCase = true) -> stringResource(R.string.half_time)
        formatStoredMinute(match.statusMinute, match.statusExtra) != null ->
            formatStoredMinute(match.statusMinute, match.statusExtra).orEmpty()
        else -> stringResource(R.string.live)
    }
    MatchStatus.Finished -> match.statusShort?.takeIf { it.equals("FT", true) } ?: "FT"
    MatchStatus.Postponed, MatchStatus.Cancelled,
    MatchStatus.Interrupted, MatchStatus.Suspended, MatchStatus.Abandoned,
    MatchStatus.Awarded, MatchStatus.Walkover, MatchStatus.Unknown -> localizedStatus(match.status)
    else -> DateTimeFormatter.ofPattern("HH:mm")
        .withZone(ZoneId.systemDefault()).format(match.kickoff)
}

@Composable fun Loading() = Column(
    Modifier.fillMaxSize(), verticalArrangement = Arrangement.Center,
    horizontalAlignment = Alignment.CenterHorizontally,
) { CircularProgressIndicator() }

@Composable fun Message(text: String, action: String? = null, onAction: (() -> Unit)? = null) = Column(
    Modifier.fillMaxSize().padding(32.dp), verticalArrangement = Arrangement.Center,
    horizontalAlignment = Alignment.CenterHorizontally,
) {
    Text(text, color = MaterialTheme.colorScheme.onSurfaceVariant, textAlign = TextAlign.Center)
    if (action != null && onAction != null) {
        TextButton(onClick = onAction, modifier = Modifier.padding(top = 12.dp)) { Text(action) }
    }
}
