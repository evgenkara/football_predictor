package com.magicscore.app.ui.navigation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.compose.LifecycleStartEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavHostController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.navArgument
import com.magicscore.app.data.FavoriteStore
import com.magicscore.app.data.SavedTournament
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.ui.matchdetail.MatchDetailViewModel
import com.magicscore.app.ui.matches.MatchesUiState
import com.magicscore.app.ui.matches.MatchesViewModel
import com.magicscore.app.ui.matches.LiveMatchesViewModel
import com.magicscore.app.ui.screens.FavoriteTeamsScreen
import com.magicscore.app.ui.screens.MatchDetailScreen
import com.magicscore.app.ui.screens.MatchesScreen
import com.magicscore.app.ui.screens.PlayerScreen
import com.magicscore.app.ui.screens.TeamScreen

@Composable
fun MagicscoreNavHost(
    navController: NavHostController,
    repository: MatchDetailRepository,
    favoriteStore: FavoriteStore,
    favoriteIds: Set<Long>,
    favoriteLeagueIds: Set<Int>,
    favoriteTournamentIds: Set<Long>,
    savedTournaments: List<SavedTournament>,
    expandedTournamentIds: Set<Long>,
    touchedTournamentIds: Set<Long>,
    matchesState: MatchesUiState,
    matchesViewModel: MatchesViewModel,
    liveViewModel: LiveMatchesViewModel,
    modifier: Modifier = Modifier,
) {
    NavHost(navController, AppRoutes.CALENDAR, modifier) {
        composable(AppRoutes.CALENDAR) {
            MatchesScreen(
                matchesState, false,
                matchesViewModel::previousDay, matchesViewModel::today,
                matchesViewModel::nextDay, matchesViewModel::selectDate, matchesViewModel::retry,
                matchesViewModel::refresh,
                { navController.navigate(AppRoutes.match(it)) },
                favoriteLeagueIds, favoriteTournamentIds, expandedTournamentIds, touchedTournamentIds,
                favoriteStore::toggleLeague, favoriteStore::toggleTournament, favoriteStore::setTournamentExpanded,
            )
        }
        composable(AppRoutes.LIVE) {
            val state by liveViewModel.uiState.collectAsStateWithLifecycle()
            LifecycleStartEffect(liveViewModel) {
                liveViewModel.startUpdates()
                onStopOrDispose { liveViewModel.stopUpdates() }
            }
            MatchesScreen(
                state, true, {}, {}, {}, {}, liveViewModel::retry, liveViewModel::refresh,
                { navController.navigate(AppRoutes.match(it)) },
                favoriteLeagueIds, favoriteTournamentIds, expandedTournamentIds, touchedTournamentIds,
                favoriteStore::toggleLeague, favoriteStore::toggleTournament, favoriteStore::setTournamentExpanded,
            )
        }
        composable(AppRoutes.FAVORITES) {
            FavoriteTeamsScreen(
                favoriteIds, favoriteLeagueIds, savedTournaments, repository,
                favoriteStore::toggle, favoriteStore::toggleLeague, favoriteStore::toggleTournament,
            ) {
                navController.navigate(AppRoutes.team(it))
            }
        }
        composable(AppRoutes.MATCH, listOf(navArgument("id") { type = NavType.StringType })) { entry ->
            val vm: MatchDetailViewModel = viewModel(entry, factory = MatchDetailViewModel.Factory(repository))
            val state by vm.uiState.collectAsStateWithLifecycle()
            LifecycleStartEffect(vm) {
                vm.startUpdates()
                onStopOrDispose { vm.stopUpdates() }
            }
            MatchDetailScreen(
                state, navController::navigateUp, vm::retry, vm::refresh,
                { navController.navigate(AppRoutes.team(it)) },
                { navController.navigate(AppRoutes.player(it)) },
                favoriteIds, favoriteStore::toggle,
            )
        }
        composable(AppRoutes.TEAM, listOf(navArgument("id") { type = NavType.StringType })) { entry ->
            TeamScreen(
                entry.arguments?.getString("id")?.toLongOrNull(), repository,
                navController::navigateUp, { navController.navigate(AppRoutes.match(it)) },
                favoriteIds, favoriteStore::toggle,
            )
        }
        composable(AppRoutes.PLAYER, listOf(navArgument("id") { type = NavType.StringType })) { entry ->
            PlayerScreen(entry.arguments?.getString("id")?.toLongOrNull(), repository, navController::navigateUp)
        }
    }
}
