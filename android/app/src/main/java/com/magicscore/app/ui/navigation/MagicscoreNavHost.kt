package com.magicscore.app.ui.navigation

import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.navigation.NavHostController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.navArgument
import com.magicscore.app.ui.screens.FutureScreen
import com.magicscore.app.ui.screens.MatchDetailPlaceholderScreen
import com.magicscore.app.ui.screens.MatchesScreen
import com.magicscore.app.ui.matches.MatchesUiState

@Composable
fun MagicscoreNavHost(
    navController: NavHostController,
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
            arguments = listOf(navArgument("id") { type = NavType.LongType }),
        ) { backStackEntry ->
            val matchId = backStackEntry.arguments?.getLong("id") ?: return@composable
            MatchDetailPlaceholderScreen(matchId = matchId)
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
