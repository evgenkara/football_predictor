package com.magicscore.app.ui.navigation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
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
import com.magicscore.app.data.SearchRepository
import com.magicscore.app.data.NotificationSettingsStore
import com.magicscore.app.data.AuthRepository
import com.magicscore.app.domain.SearchResultType
import com.magicscore.app.ui.matchdetail.MatchDetailViewModel
import com.magicscore.app.ui.matches.MatchesUiState
import com.magicscore.app.ui.matches.MatchesViewModel
import com.magicscore.app.ui.matches.LiveMatchesViewModel
import com.magicscore.app.ui.screens.FavoriteTeamsScreen
import com.magicscore.app.ui.screens.MatchDetailScreen
import com.magicscore.app.ui.screens.MatchesScreen
import com.magicscore.app.ui.screens.PlayerScreen
import com.magicscore.app.ui.screens.TeamScreen
import com.magicscore.app.ui.screens.SearchScreen
import com.magicscore.app.ui.screens.SettingsScreen
import com.magicscore.app.ui.screens.AccountScreen
import com.magicscore.app.ui.screens.CompetitionScreen
import com.magicscore.app.ui.search.SearchViewModel

@Composable
fun MagicscoreNavHost(
    navController: NavHostController,
    repository: MatchDetailRepository,
    favoriteStore: FavoriteStore,
    favoriteIds: Set<Long>,
    searchRepository: SearchRepository,
    notificationSettings: NotificationSettingsStore,
    authRepository: AuthRepository,
    favoriteLeagueIds: Set<Int>,
    favoriteTournamentIds: Set<Long>,
    savedTournaments: List<SavedTournament>,
    expandedTournamentIds: Set<Long>,
    touchedTournamentIds: Set<Long>,
    favoriteHintPending: Boolean,
    onDismissFavoriteHint: () -> Unit,
    matchesState: MatchesUiState,
    matchesViewModel: MatchesViewModel,
    liveViewModel: LiveMatchesViewModel,
    onMenu: () -> Unit,
    modifier: Modifier = Modifier,
) {
    NavHost(navController, AppRoutes.CALENDAR, modifier) {
        composable(AppRoutes.CALENDAR) {
            MatchesScreen(
                matchesState, false,
                matchesViewModel::previousDay, matchesViewModel::today,
                matchesViewModel::nextDay, matchesViewModel::selectDate, matchesViewModel::retry,
                matchesViewModel::refresh,
                onMenu, { navController.navigate(AppRoutes.SEARCH) },
                { navController.navigate(AppRoutes.match(it)) },
                favoriteLeagueIds, favoriteTournamentIds, expandedTournamentIds, touchedTournamentIds,
                favoriteStore::toggleLeague, favoriteStore::toggleTournament, favoriteStore::setTournamentExpanded,
                favoriteHintPending, onDismissFavoriteHint,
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
                onMenu, { navController.navigate(AppRoutes.SEARCH) },
                { navController.navigate(AppRoutes.match(it)) },
                favoriteLeagueIds, favoriteTournamentIds, expandedTournamentIds, touchedTournamentIds,
                favoriteStore::toggleLeague, favoriteStore::toggleTournament, favoriteStore::setTournamentExpanded,
                false, {},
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
        composable(AppRoutes.SEARCH) { entry ->
            val vm: SearchViewModel = viewModel(entry, factory = SearchViewModel.Factory(searchRepository))
            val state by vm.uiState.collectAsStateWithLifecycle()
            SearchScreen(state, vm::setQuery, navController::navigateUp) { result ->
                when (result.type) {
                    SearchResultType.Team -> navController.navigate(AppRoutes.team(result.id))
                    SearchResultType.Player -> navController.navigate(AppRoutes.player(result.id))
                    SearchResultType.Competition -> navController.navigate(AppRoutes.competition(result.id))
                }
            }
        }
        composable(AppRoutes.SETTINGS) { SettingsScreen(notificationSettings, navController::navigateUp) }
        composable(AppRoutes.ACCOUNT) { AccountScreen(authRepository, navController::navigateUp) }
        composable(AppRoutes.COMPETITION, listOf(navArgument("id") { type = NavType.StringType })) { entry ->
            CompetitionScreen(
                entry.arguments?.getString("id")?.toLongOrNull(), repository,
                navController::navigateUp, { navController.navigate(AppRoutes.match(it)) },
            )
        }
        composable(AppRoutes.MATCH, listOf(navArgument("id") { type = NavType.StringType })) { entry ->
            val vm: MatchDetailViewModel = viewModel(entry, factory = MatchDetailViewModel.Factory(repository))
            val state by vm.uiState.collectAsStateWithLifecycle()
            val account by authRepository.state.collectAsStateWithLifecycle()
            var previousAuthentication by remember(entry) { mutableStateOf<Boolean?>(null) }
            LaunchedEffect(account.authenticated) {
                val previous = previousAuthentication
                previousAuthentication = account.authenticated
                if (previous != null && previous != account.authenticated) vm.refresh()
            }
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
                { navController.navigate(AppRoutes.player(it)) },
                favoriteIds, favoriteStore::toggle,
            )
        }
        composable(AppRoutes.PLAYER, listOf(navArgument("id") { type = NavType.StringType })) { entry ->
            PlayerScreen(entry.arguments?.getString("id")?.toLongOrNull(), repository, navController::navigateUp)
        }
    }
}
