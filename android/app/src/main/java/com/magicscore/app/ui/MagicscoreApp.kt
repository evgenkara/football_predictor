package com.magicscore.app.ui

import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.ui.platform.LocalContext
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CalendarMonth
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.SportsSoccer
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Login
import androidx.compose.material.icons.filled.Logout
import androidx.compose.material.icons.filled.Person
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationRail
import androidx.compose.material3.NavigationRailItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.NavigationDrawerItem
import androidx.compose.material3.rememberDrawerState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import com.magicscore.app.R
import com.magicscore.app.data.FavoriteStore
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.data.MatchesRepository
import com.magicscore.app.data.SearchRepository
import com.magicscore.app.data.NotificationSettingsStore
import com.magicscore.app.data.AuthRepository
import com.magicscore.app.notifications.MatchReminderScheduler
import androidx.compose.runtime.LaunchedEffect
import com.magicscore.app.ui.matches.MatchesContentState
import com.magicscore.app.data.isFavouriteTournament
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
    searchRepository: SearchRepository,
    notificationSettings: NotificationSettingsStore,
    reminderScheduler: MatchReminderScheduler,
    authRepository: AuthRepository,
) {
    val navController = rememberNavController()
    val context = LocalContext.current
    val auth by authRepository.state.collectAsState()
    LaunchedEffect(authRepository) { authRepository.refreshProfile() }
    val matchesViewModel: MatchesViewModel = viewModel(factory = MatchesViewModel.Factory(matchesRepository))
    val liveViewModel: LiveMatchesViewModel = viewModel(factory = LiveMatchesViewModel.Factory(matchesRepository))
    val matchesState by matchesViewModel.uiState.collectAsState()
    val favoriteIds by favoriteStore.teamIds.collectAsState()
    val favoriteLeagueIds by favoriteStore.leagueIds.collectAsState()
    val favoriteTournamentIds by favoriteStore.tournamentIds.collectAsState()
    val savedTournaments by favoriteStore.savedTournaments.collectAsState()
    val expandedTournamentIds by favoriteStore.expandedTournamentIds.collectAsState()
    val touchedTournamentIds by favoriteStore.touchedTournamentIds.collectAsState()
    val favoriteHintPending by favoriteStore.favoriteHintPending.collectAsState()
    val remindersEnabled by notificationSettings.matchReminders.collectAsState()
    val backStack by navController.currentBackStackEntryAsState()
    val current = backStack?.destination?.route
    val isRoot = destinations.any { it.route == current }
    LaunchedEffect(matchesState.content, favoriteIds, favoriteLeagueIds, favoriteTournamentIds, remindersEnabled) {
        if (!remindersEnabled) {
            reminderScheduler.cancelAll()
        } else {
            val groups = (matchesState.content as? MatchesContentState.Ready)?.groups.orEmpty()
            reminderScheduler.schedule(groups.flatMap { group ->
                val favoriteLeague = isFavouriteTournament(
                    group.tournament, favoriteLeagueIds, favoriteTournamentIds,
                )
                group.matches.filter { match ->
                    favoriteLeague || match.homeTeam.id in favoriteIds || match.awayTeam.id in favoriteIds
                }
            })
        }
    }
    val drawerState = rememberDrawerState(DrawerValue.Closed)
    val scope = rememberCoroutineScope()
    fun go(route: String) {
        scope.launch { drawerState.close() }
        if (route in destinations.map { it.route }) navController.navigateRoot(route)
        else navController.navigate(route) { launchSingleTop = true }
    }

    ModalNavigationDrawer(
        drawerState = drawerState,
        gesturesEnabled = isRoot,
        drawerContent = {
            ModalDrawerSheet {
                Text(stringResource(R.string.app_name), style = MaterialTheme.typography.titleLarge,
                    color = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.padding(20.dp))
                destinations.forEach { destination ->
                    NavigationDrawerItem(
                        label = { Text(stringResource(destination.label)) },
                        selected = current == destination.route,
                        onClick = { go(destination.route) },
                        icon = { Icon(destination.icon, null) },
                    )
                }
                NavigationDrawerItem(
                    label = { Text(stringResource(R.string.search)) },
                    selected = current == AppRoutes.SEARCH,
                    onClick = { go(AppRoutes.SEARCH) },
                    icon = { Icon(Icons.Default.Search, null) },
                )
                NavigationDrawerItem(
                    label = {
                        Text(
                            if (auth.authenticated) {
                                auth.username ?: auth.email ?: stringResource(R.string.account)
                            } else stringResource(R.string.login)
                        )
                    },
                    selected = false,
                    onClick = {
                        if (!auth.authenticated) {
                            scope.launch { drawerState.close() }
                            authRepository.startLogin(context)
                        } else {
                            go(AppRoutes.ACCOUNT)
                        }
                    },
                    icon = {
                        Icon(
                            if (auth.authenticated) Icons.Default.Person else Icons.Default.Login,
                            null
                        )
                    },
                )
                if (auth.authenticated) {
                    NavigationDrawerItem(
                        label = { Text(stringResource(R.string.logout)) },
                        selected = false,
                        onClick = {
                            scope.launch {
                                drawerState.close()
                                authRepository.logout()
                            }
                        },
                        icon = { Icon(Icons.Default.Logout, null) },
                    )
                }
                NavigationDrawerItem(
                    label = { Text(stringResource(R.string.settings)) },
                    selected = current == AppRoutes.SETTINGS,
                    onClick = { go(AppRoutes.SETTINGS) },
                    icon = { Icon(Icons.Default.Settings, null) },
                )
            }
        },
    ) { BoxWithConstraints {
        val wide = maxWidth >= 840.dp
        val navigation: @Composable () -> Unit = {
            if (wide) NavigationRail {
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
                searchRepository,
                notificationSettings,
                authRepository,
                favoriteLeagueIds, favoriteTournamentIds, savedTournaments, expandedTournamentIds, touchedTournamentIds,
                favoriteHintPending, favoriteStore::dismissFavoriteHint,
                matchesState, matchesViewModel, liveViewModel,
                { scope.launch { drawerState.open() } }, Modifier.weight(1f),
            )
        } else Scaffold(bottomBar = { if (isRoot) navigation() }) { padding ->
            MagicscoreNavHost(
                navController, matchDetailRepository, favoriteStore, favoriteIds,
                searchRepository,
                notificationSettings,
                authRepository,
                favoriteLeagueIds, favoriteTournamentIds, savedTournaments, expandedTournamentIds, touchedTournamentIds,
                favoriteHintPending, favoriteStore::dismissFavoriteHint,
                matchesState, matchesViewModel, liveViewModel,
                { scope.launch { drawerState.open() } }, Modifier.padding(padding),
            )
        }
    } }
}

private fun androidx.navigation.NavHostController.navigateRoot(route: String) {
    navigate(route) {
        launchSingleTop = true
        restoreState = true
        popUpTo(AppRoutes.CALENDAR) { saveState = true }
    }
}
