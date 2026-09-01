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
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.ui.matchdetail.MatchDetailViewModel
import com.magicscore.app.ui.screens.FutureScreen
import com.magicscore.app.ui.screens.MatchDetailScreen
import com.magicscore.app.ui.screens.MatchesScreen
import com.magicscore.app.ui.matches.MatchesUiState

@Composable
fun MagicscoreNavHost(
    navController: NavHostController,
    matchDetailRepository: MatchDetailRepository,
    matchesState: MatchesUiState,
    onPreviousDay: () -> Unit,
    onToday: () -> Unit,
    onNextDay: () -> Unit,
    onRetry: () -> Unit,
    modifier: Modifier = Modifier,
) {
    NavHost(
        navController = navController,
        startDestination = AppRoutes.MATCHES,
        modifier = modifier,
    ) {
        composable(AppRoutes.MATCHES) {
            MatchesScreen(
                state = matchesState,
                onPreviousDay = onPreviousDay,
                onToday = onToday,
                onNextDay = onNextDay,
                onRetry = onRetry,
                onMatchClick = { matchId ->
                    navController.navigate(AppRoutes.matchDetail(matchId))
                },
            )
        }
        composable(
            route = AppRoutes.MATCH_DETAIL,
            arguments = listOf(navArgument("id") { type = NavType.StringType }),
        ) { backStackEntry ->
            val detailViewModel: MatchDetailViewModel = viewModel(
                viewModelStoreOwner = backStackEntry,
                factory = MatchDetailViewModel.Factory(matchDetailRepository),
            )
            val state by detailViewModel.uiState.collectAsState()
            MatchDetailScreen(
                state = state,
                onBack = navController::navigateUp,
                onRetryPrimary = detailViewModel::retryPrimary,
                onRetryStatistics = detailViewModel::retryStatistics,
                onRetryPrediction = detailViewModel::retryPrediction,
            )
        }
        composable(AppRoutes.FAVORITES) {
            FutureScreen(title = "Favorites")
        }
        composable(AppRoutes.PREDICTIONS) {
            FutureScreen(title = "Predictions")
        }
        composable(AppRoutes.MORE) {
            FutureScreen(title = "More")
        }
    }
}
