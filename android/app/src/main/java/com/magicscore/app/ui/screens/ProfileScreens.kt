package com.magicscore.app.ui.screens

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.outlined.FavoriteBorder
import androidx.compose.material3.Card
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import com.magicscore.app.R
import com.magicscore.app.data.LookupResult
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.data.RepositoryException
import com.magicscore.app.data.SUPPORTED_FAVORITE_LEAGUES
import com.magicscore.app.data.SavedTournament
import com.magicscore.app.domain.PlayerDetail
import com.magicscore.app.domain.TeamDetail
import com.magicscore.app.domain.TournamentSummary
import com.magicscore.app.ui.components.TeamLogo

private sealed interface ResourceState<out T> {
    data object Loading : ResourceState<Nothing>
    data object Missing : ResourceState<Nothing>
    data class Ready<T>(val value: T) : ResourceState<T>
    data class Error(val message: Int) : ResourceState<Nothing>
}

@Composable
fun TeamScreen(
    id: Long?, repository: MatchDetailRepository, onBack: () -> Unit, onMatch: (Long) -> Unit,
    favorites: Set<Long>, toggle: (Long) -> Unit,
) {
    var state by remember(id) { mutableStateOf<ResourceState<TeamDetail>>(ResourceState.Loading) }
    LaunchedEffect(id) {
        state = try {
            if (id == null) ResourceState.Missing else when (val result = repository.getTeam(id)) {
                LookupResult.NotFound -> ResourceState.Missing
                is LookupResult.Found -> ResourceState.Ready(result.value)
            }
        } catch (_: Exception) { ResourceState.Error(R.string.network_error) }
    }
    when (val current = state) {
        ResourceState.Loading -> Loading()
        ResourceState.Missing -> Message(stringResource(R.string.not_found))
        is ResourceState.Error -> Message(stringResource(current.message))
        is ResourceState.Ready -> TeamContent(current.value, onBack, onMatch, favorites, toggle)
    }
}

@Composable private fun TeamContent(
    detail: TeamDetail, onBack: () -> Unit, onMatch: (Long) -> Unit,
    favorites: Set<Long>, toggle: (Long) -> Unit,
) = LazyColumn(Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
    item {
        Row(Modifier.fillMaxWidth()) {
            IconButton(onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, stringResource(R.string.back)) }
            AsyncImage(detail.team.logo, null, Modifier.padding(4.dp))
            Column(Modifier.weight(1f).padding(8.dp)) {
                Text(detail.team.name, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
                detail.country?.let { Text(it, color = MaterialTheme.colorScheme.onSurfaceVariant) }
            }
            IconButton({ toggle(detail.team.id) }) {
                Icon(if (detail.team.id in favorites) Icons.Default.Favorite else Icons.Outlined.FavoriteBorder,
                    stringResource(if (detail.team.id in favorites) R.string.remove_favorite else R.string.add_favorite),
                    tint = MaterialTheme.colorScheme.primary)
            }
        }
    }
    if (detail.upcomingMatches.isNotEmpty()) {
        item { SectionTitle(stringResource(R.string.upcoming_matches)) }
        items(detail.upcomingMatches, key = { "u-${it.id}" }) { MatchCard(it) { onMatch(it.id) } }
    }
    if (detail.recentMatches.isNotEmpty()) {
        item { SectionTitle(stringResource(R.string.recent_matches)) }
        items(detail.recentMatches, key = { "r-${it.id}" }) { MatchCard(it) { onMatch(it.id) } }
    }
    detail.standings?.let { table ->
        item { SectionTitle(stringResource(R.string.standings)) }
        items(table.rows, key = { "s-${it.rank}-${it.teamName}" }) { row ->
            Row(Modifier.fillMaxWidth().padding(8.dp)) {
                Text(row.rank?.toString() ?: "—", Modifier.padding(end = 12.dp))
                TeamLogo(row.teamLogo, row.teamName, 24.dp, Modifier.padding(end = 8.dp))
                Text(row.teamName, Modifier.weight(1f), fontWeight = if (row.highlighted) FontWeight.Bold else FontWeight.Normal)
                Text(listOf(row.played, row.goalDiff, row.points).joinToString("  ") { it?.toString() ?: "—" })
            }
        }
    }
}

@Composable
fun PlayerScreen(id: Long?, repository: MatchDetailRepository, onBack: () -> Unit) {
    var state by remember(id) { mutableStateOf<ResourceState<PlayerDetail>>(ResourceState.Loading) }
    var attempt by remember(id) { mutableStateOf(0) }
    LaunchedEffect(id, attempt) {
        state = try {
            if (id == null) ResourceState.Missing else when (val result = repository.getPlayer(id)) {
                LookupResult.NotFound -> ResourceState.Missing
                is LookupResult.Found -> ResourceState.Ready(result.value)
            }
        } catch (_: RepositoryException.Connectivity) {
            ResourceState.Error(R.string.player_network_error)
        } catch (_: RepositoryException.MalformedResponse) {
            ResourceState.Error(R.string.player_data_error)
        } catch (_: RepositoryException.Http) {
            ResourceState.Error(R.string.player_server_error)
        } catch (_: Exception) {
            ResourceState.Error(R.string.player_data_error)
        }
    }
    when (val current = state) {
        ResourceState.Loading -> Loading()
        ResourceState.Missing -> Message(
            stringResource(R.string.not_found), stringResource(R.string.retry),
        ) { attempt += 1 }
        is ResourceState.Error -> Message(
            stringResource(current.message), stringResource(R.string.retry),
        ) { attempt += 1 }
        is ResourceState.Ready -> PlayerProfileContent(current.value, onBack)
    }
}

@Composable
fun FavoriteTeamsScreen(
    ids: Set<Long>, leagueIds: Set<Int>, tournaments: List<SavedTournament>,
    repository: MatchDetailRepository,
    toggle: (Long) -> Unit, toggleLeague: (Int) -> Unit,
    toggleTournament: (TournamentSummary) -> Unit, onTeam: (Long) -> Unit,
) {
    var teams by remember { mutableStateOf<List<TeamDetail>?>(null) }
    LaunchedEffect(ids) {
        teams = ids.mapNotNull { id ->
            try { (repository.getTeam(id) as? LookupResult.Found)?.value } catch (_: Exception) { null }
        }
    }
    Column(Modifier.fillMaxSize()) {
        Text(stringResource(R.string.favorites), Modifier.padding(20.dp), style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
        Text(
            stringResource(R.string.favorite_leagues),
            Modifier.padding(horizontal = 20.dp, vertical = 4.dp),
            style = MaterialTheme.typography.titleMedium,
        )
        LazyColumn(
            Modifier.fillMaxWidth().weight(1f).padding(horizontal = 12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            items(SUPPORTED_FAVORITE_LEAGUES, key = { "league-${it.apiFootballId}" }) { league ->
                Card(Modifier.fillMaxWidth().clickable { toggleLeague(league.apiFootballId) }) {
                    Row(Modifier.fillMaxWidth().padding(16.dp)) {
                        Text(league.name, Modifier.weight(1f), fontWeight = FontWeight.SemiBold)
                        Icon(
                            if (league.apiFootballId in leagueIds) Icons.Default.Favorite else Icons.Outlined.FavoriteBorder,
                            stringResource(if (league.apiFootballId in leagueIds) R.string.remove_favorite else R.string.add_favorite),
                            tint = MaterialTheme.colorScheme.primary,
                        )
                    }
                }
            }
            if (tournaments.isNotEmpty()) {
                item { SectionTitle(stringResource(R.string.favorite_other_leagues)) }
                items(tournaments, key = { "custom-league-${it.id}" }) { tournament ->
                    Card(Modifier.fillMaxWidth().clickable {
                        toggleTournament(TournamentSummary(
                            tournament.id, tournament.name, tournament.country, null, tournament.logo,
                        ))
                    }) {
                        Row(Modifier.fillMaxWidth().padding(12.dp),
                            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            TeamLogo(tournament.logo, tournament.name, 28.dp)
                            Column(Modifier.weight(1f)) {
                                Text(tournament.name, fontWeight = FontWeight.SemiBold)
                                tournament.country?.let { Text(it, style = MaterialTheme.typography.labelSmall) }
                            }
                            Icon(Icons.Default.Favorite,
                                contentDescription = stringResource(R.string.remove_favorite),
                                tint = MaterialTheme.colorScheme.primary)
                        }
                    }
                }
            }
            item { SectionTitle(stringResource(R.string.favorite_teams)) }
            when {
                ids.isEmpty() -> item { Text(stringResource(R.string.no_favorites), Modifier.padding(8.dp)) }
                teams == null -> item { androidx.compose.material3.CircularProgressIndicator(Modifier.padding(24.dp)) }
                else -> items(teams.orEmpty(), key = { "team-${it.team.id}" }) { detail ->
                    Card(Modifier.fillMaxWidth().clickable { onTeam(detail.team.id) }) {
                        Row(Modifier.fillMaxWidth().padding(16.dp)) {
                            Text(detail.team.name, Modifier.weight(1f), fontWeight = FontWeight.SemiBold)
                            IconButton({ toggle(detail.team.id) }) { Icon(Icons.Default.Favorite, stringResource(R.string.remove_favorite), tint = MaterialTheme.colorScheme.primary) }
                        }
                    }
                }
            }
        }
    }
}

@Composable private fun SectionTitle(text: String) = Text(text, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 12.dp))
