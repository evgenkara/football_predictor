package com.magicscore.app.ui

import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Star
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.semantics.semantics
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.lifecycle.viewmodel.compose.viewModel
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.data.MatchesRepository
import com.magicscore.app.ui.components.MagicscoreTopBar
import com.magicscore.app.ui.navigation.AppRoutes
import com.magicscore.app.ui.navigation.MagicscoreNavHost
import com.magicscore.app.ui.matches.MatchesViewModel

private data class PrimaryDestination(
    val route: String,
    val label: String,
    val icon: ImageVector,
    val enabled: Boolean,
)

private val primaryDestinations = listOf(
    PrimaryDestination(AppRoutes.MATCHES, "Matches", Icons.Default.Home, enabled = true),
    PrimaryDestination(AppRoutes.FAVORITES, "Favorites", Icons.Default.Favorite, enabled = false),
    PrimaryDestination(AppRoutes.PREDICTIONS, "Predictions", Icons.Default.Star, enabled = false),
    PrimaryDestination(AppRoutes.MORE, "More", Icons.Default.MoreVert, enabled = false),
)

@Composable
fun MagicscoreApp(
    matchesRepository: MatchesRepository,
    matchDetailRepository: MatchDetailRepository,
) {
    val navController = rememberNavController()
    val matchesViewModel: MatchesViewModel = viewModel(
        factory = MatchesViewModel.Factory(matchesRepository),
    )
    val matchesState by matchesViewModel.uiState.collectAsState()
    val backStackEntry by navController.currentBackStackEntryAsState()
    val currentRoute = backStackEntry?.destination?.route

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        topBar = { MagicscoreTopBar(backendHealth = matchesState.backendHealth) },
        bottomBar = {
            NavigationBar(containerColor = MaterialTheme.colorScheme.surface) {
                primaryDestinations.forEach { destination ->
                    val selected = currentRoute == destination.route
                    NavigationBarItem(
                        modifier = if (destination.enabled) {
                            Modifier
                        } else {
                            Modifier.semantics {
                                stateDescription = "Available in a future stage"
                            }
                        },
                        selected = selected,
                        enabled = destination.enabled,
                        onClick = {
                            navController.navigate(destination.route) {
                                launchSingleTop = true
                                restoreState = true
                                popUpTo(AppRoutes.MATCHES) {
                                    saveState = true
                                }
                            }
                        },
                        icon = {
                            Icon(
                                imageVector = destination.icon,
                                contentDescription = null,
                            )
                        },
                        label = { Text(destination.label) },
                        alwaysShowLabel = true,
                        colors = NavigationBarItemDefaults.colors(
                            selectedIconColor = MaterialTheme.colorScheme.primary,
                            selectedTextColor = MaterialTheme.colorScheme.primary,
                            indicatorColor = MaterialTheme.colorScheme.surfaceVariant,
                            unselectedIconColor = MaterialTheme.colorScheme.onSurfaceVariant,
                            unselectedTextColor = MaterialTheme.colorScheme.onSurfaceVariant,
                            disabledIconColor = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.45f),
                            disabledTextColor = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.45f),
                        ),
                    )
                }
            }
        },
    ) { innerPadding ->
        MagicscoreNavHost(
            navController = navController,
            matchDetailRepository = matchDetailRepository,
            matchesState = matchesState,
            onPreviousDay = matchesViewModel::previousDay,
            onToday = matchesViewModel::today,
            onNextDay = matchesViewModel::nextDay,
            onRetry = matchesViewModel::retry,
            modifier = Modifier.padding(innerPadding),
        )
    }
}
