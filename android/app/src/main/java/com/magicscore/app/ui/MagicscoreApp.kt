package com.magicscore.app.ui

import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CalendarMonth
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.SportsSoccer
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationRail
import androidx.compose.material3.NavigationRailItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import com.magicscore.app.R
import com.magicscore.app.data.FavoriteStore
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.data.MatchesRepository
import com.magicscore.app.ui.matches.MatchesViewModel
import com.magicscore.app.ui.matches.LiveMatchesViewModel
import com.magicscore.app.ui.navigation.AppRoutes
import com.magicscore.app.ui.navigation.MagicscoreNavHost

private data class Destination(val route: String, val label: Int, val icon: ImageVector)
private val destinations = listOf(
    Destination(AppRoutes.CALENDAR, R.string.calendar, Icons.Default.CalendarMonth),
    Destination(AppRoutes.LIVE, R.string.live, Icons.Default.SportsSoccer),
    Destination(AppRoutes.FAVORITES, R.string.favorites, Icons.Default.Favorite),
)

@Composable
fun MagicscoreApp(
    matchesRepository: MatchesRepository,
    matchDetailRepository: MatchDetailRepository,
    favoriteStore: FavoriteStore,
) {
    val navController = rememberNavController()
    val matchesViewModel: MatchesViewModel = viewModel(factory = MatchesViewModel.Factory(matchesRepository))
    val liveViewModel: LiveMatchesViewModel = viewModel(factory = LiveMatchesViewModel.Factory(matchesRepository))
    val matchesState by matchesViewModel.uiState.collectAsState()
    val favoriteIds by favoriteStore.teamIds.collectAsState()
    val favoriteLeagueIds by favoriteStore.leagueIds.collectAsState()
    val favoriteTournamentIds by favoriteStore.tournamentIds.collectAsState()
    val savedTournaments by favoriteStore.savedTournaments.collectAsState()
    val expandedTournamentIds by favoriteStore.expandedTournamentIds.collectAsState()
    val touchedTournamentIds by favoriteStore.touchedTournamentIds.collectAsState()
    val backStack by navController.currentBackStackEntryAsState()
    val current = backStack?.destination?.route
    val isRoot = destinations.any { it.route == current }

    BoxWithConstraints {
        val wide = maxWidth >= 840.dp
        val navigation: @Composable () -> Unit = {
            if (wide) NavigationRail {
                Text("M", color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.headlineMedium)
                destinations.forEach { destination ->
                    NavigationRailItem(
                        selected = current == destination.route,
                        onClick = { navController.navigateRoot(destination.route) },
                        icon = { Icon(destination.icon, null) },
                        label = { Text(stringResource(destination.label)) },
                    )
                }
            } else NavigationBar {
                destinations.forEach { destination ->
                    NavigationBarItem(
                        selected = current == destination.route,
                        onClick = { navController.navigateRoot(destination.route) },
                        icon = { Icon(destination.icon, null) },
                        label = { Text(stringResource(destination.label)) },
                    )
                }
            }
        }

        if (wide) Row {
            navigation()
            MagicscoreNavHost(
                navController, matchDetailRepository, favoriteStore, favoriteIds,
                favoriteLeagueIds, favoriteTournamentIds, savedTournaments, expandedTournamentIds, touchedTournamentIds,
                matchesState, matchesViewModel, liveViewModel, Modifier.weight(1f),
            )
        } else Scaffold(bottomBar = { if (isRoot) navigation() }) { padding ->
            MagicscoreNavHost(
                navController, matchDetailRepository, favoriteStore, favoriteIds,
                favoriteLeagueIds, favoriteTournamentIds, savedTournaments, expandedTournamentIds, touchedTournamentIds,
                matchesState, matchesViewModel, liveViewModel, Modifier.padding(padding),
            )
        }
    }
}

private fun androidx.navigation.NavHostController.navigateRoot(route: String) {
    navigate(route) {
        launchSingleTop = true
        restoreState = true
        popUpTo(AppRoutes.CALENDAR) { saveState = true }
    }
}
