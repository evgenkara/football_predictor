package com.magicscore.app.ui.navigation

import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import com.magicscore.app.ui.screens.FutureScreen
import com.magicscore.app.ui.screens.MatchesScreen

@Composable
fun MagicscoreNavHost(
    navController: NavHostController,
    modifier: Modifier = Modifier,
) {
    NavHost(
        navController = navController,
        startDestination = AppRoutes.MATCHES,
        modifier = modifier,
    ) {
        composable(AppRoutes.MATCHES) {
            MatchesScreen()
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
