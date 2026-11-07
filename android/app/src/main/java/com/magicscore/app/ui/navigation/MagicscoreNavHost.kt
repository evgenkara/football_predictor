package com.magicscore.app.ui.navigation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavHostController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.navArgument
import com.magicscore.app.data.FavoriteStore
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.ui.matchdetail.MatchDetailViewModel
import com.magicscore.app.ui.matches.MatchesUiState
import com.magicscore.app.ui.matches.MatchesViewModel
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
    matchesState: MatchesUiState,
    matchesViewModel: MatchesViewModel,
    modifier: Modifier = Modifier,
) {
    NavHost(navController, AppRoutes.CALENDAR, modifier) {
        composable(AppRoutes.CALENDAR) {
            MatchesScreen(matchesState, false, matchesViewModel, { navController.navigate(AppRoutes.match(it)) })
        }
        composable(AppRoutes.LIVE) {
            MatchesScreen(matchesState, true, matchesViewModel, { navController.navigate(AppRoutes.match(it)) })
        }
        composable(AppRoutes.FAVORITES) {
            FavoriteTeamsScreen(favoriteIds, repository, favoriteStore::toggle) {
                navController.navigate(AppRoutes.team(it))
            }
        }
        composable(AppRoutes.MATCH, listOf(navArgument("id") { type = NavType.StringType })) { entry ->
            val vm: MatchDetailViewModel = viewModel(entry, factory = MatchDetailViewModel.Factory(repository))
            val state by vm.uiState.collectAsState()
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
