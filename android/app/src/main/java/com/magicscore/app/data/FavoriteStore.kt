package com.magicscore.app.data

import android.content.Context
import com.magicscore.app.domain.TournamentSummary
import androidx.core.content.edit
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

interface FavoriteStore {
    val teamIds: StateFlow<Set<Long>>
    val leagueIds: StateFlow<Set<Int>>
    val tournamentIds: StateFlow<Set<Long>>
    val savedTournaments: StateFlow<List<SavedTournament>>
    val expandedTournamentIds: StateFlow<Set<Long>>
    val touchedTournamentIds: StateFlow<Set<Long>>
    val favoriteHintPending: StateFlow<Boolean>
    fun toggle(teamId: Long)
    fun mergeTeams(teamIds: Set<Long>)
    fun toggleLeague(apiFootballId: Int)
    fun toggleTournament(tournament: TournamentSummary)
    fun setTournamentExpanded(tournamentId: Long, expanded: Boolean)
    fun dismissFavoriteHint()
}

class LocalFavoriteStore(context: Context) : FavoriteStore {
    private val preferences = context.getSharedPreferences("local_favorites", Context.MODE_PRIVATE)
    private val state = MutableStateFlow(
        preferences.getStringSet(TEAM_KEY, emptySet()).orEmpty().mapNotNull(String::toLongOrNull).toSet(),
    )
    override val teamIds = state.asStateFlow()
    private val leagueState = MutableStateFlow(
        if (preferences.contains(LEAGUE_KEY)) {
            preferences.getStringSet(LEAGUE_KEY, emptySet()).orEmpty().mapNotNull(String::toIntOrNull).toSet()
        } else DEFAULT_FAVORITE_LEAGUE_IDS
    )
    override val leagueIds = leagueState.asStateFlow()
    private val tournamentState = MutableStateFlow(
        preferences.getStringSet(TOURNAMENT_KEY, emptySet()).orEmpty()
            .mapNotNull(String::toLongOrNull).toSet(),
    )
    override val tournamentIds = tournamentState.asStateFlow()
    private val savedTournamentState = MutableStateFlow(
        tournamentState.value.mapNotNull { id ->
            preferences.getString("tournament_name_$id", null)?.let { name ->
                SavedTournament(id, name,
                    preferences.getString("tournament_country_$id", null),
                    preferences.getString("tournament_logo_$id", null))
            }
        }.sortedBy { it.name },
    )
    override val savedTournaments = savedTournamentState.asStateFlow()
    private val expandedState = MutableStateFlow(
        preferences.getStringSet(EXPANDED_KEY, emptySet()).orEmpty().mapNotNull(String::toLongOrNull).toSet(),
    )
    override val expandedTournamentIds = expandedState.asStateFlow()
    private val touchedState = MutableStateFlow(
        preferences.getStringSet(TOUCHED_KEY, emptySet()).orEmpty().mapNotNull(String::toLongOrNull).toSet(),
    )
    override val touchedTournamentIds = touchedState.asStateFlow()
    private val hintState = MutableStateFlow(!preferences.getBoolean(HINT_SEEN_KEY, false))
    override val favoriteHintPending = hintState.asStateFlow()

    override fun toggle(teamId: Long) {
        require(teamId > 0)
        val next = state.value.toMutableSet().also {
            if (!it.add(teamId)) it.remove(teamId)
        }.toSet()
        preferences.edit { putStringSet(TEAM_KEY, next.map(Long::toString).toSet()) }
        state.value = next
    }

    override fun mergeTeams(teamIds: Set<Long>) {
        val verified = teamIds.filter { it > 0 }.toSet()
        val next = state.value + verified
        preferences.edit { putStringSet(TEAM_KEY, next.map(Long::toString).toSet()) }
        state.value = next
    }

    override fun toggleLeague(apiFootballId: Int) {
        require(apiFootballId > 0)
        val next = leagueState.value.toMutableSet().also {
            if (!it.add(apiFootballId)) it.remove(apiFootballId)
        }.toSet()
        preferences.edit { putStringSet(LEAGUE_KEY, next.map(Int::toString).toSet()) }
        leagueState.value = next
    }

    override fun toggleTournament(tournament: TournamentSummary) {
        require(tournament.id > 0)
        val id = tournament.id
        val adding = id !in tournamentState.value
        val next = tournamentState.value.toMutableSet().also {
            if (adding) it.add(id) else it.remove(id)
        }.toSet()
        preferences.edit {
            putStringSet(TOURNAMENT_KEY, next.map(Long::toString).toSet())
            if (adding) {
                putString("tournament_name_$id", tournament.name)
                putString("tournament_country_$id", tournament.country)
                putString("tournament_logo_$id", tournament.logo)
            } else {
                remove("tournament_name_$id")
                remove("tournament_country_$id")
                remove("tournament_logo_$id")
            }
        }
        tournamentState.value = next
        savedTournamentState.value = if (adding) {
            (savedTournamentState.value + SavedTournament(
                id, tournament.name, tournament.country, tournament.logo,
            )).sortedBy { it.name }
        } else savedTournamentState.value.filterNot { it.id == id }
    }

    override fun setTournamentExpanded(tournamentId: Long, expanded: Boolean) {
        require(tournamentId > 0)
        val next = expandedState.value.toMutableSet().also {
            if (expanded) it.add(tournamentId) else it.remove(tournamentId)
        }.toSet()
        preferences.edit { putStringSet(EXPANDED_KEY, next.map(Long::toString).toSet()) }
        expandedState.value = next
        val touched = touchedState.value + tournamentId
        preferences.edit { putStringSet(TOUCHED_KEY, touched.map(Long::toString).toSet()) }
        touchedState.value = touched
    }

    override fun dismissFavoriteHint() {
        preferences.edit { putBoolean(HINT_SEEN_KEY, true) }
        hintState.value = false
    }

    private companion object {
        const val TEAM_KEY = "team_ids"
        const val LEAGUE_KEY = "league_ids"
        const val TOURNAMENT_KEY = "tournament_ids"
        const val EXPANDED_KEY = "expanded_tournament_ids"
        const val TOUCHED_KEY = "touched_tournament_ids"
        const val HINT_SEEN_KEY = "favorite_hint_seen"
    }
}

data class SavedTournament(
    val id: Long, val name: String, val country: String?, val logo: String?,
)

val DEFAULT_FAVORITE_LEAGUE_IDS = setOf(39, 140, 135, 78, 61, 333)

data class FavoriteLeague(val apiFootballId: Int, val name: String)
val SUPPORTED_FAVORITE_LEAGUES = listOf(
    FavoriteLeague(39, "Premier League"),
    FavoriteLeague(140, "LaLiga"),
    FavoriteLeague(135, "Serie A"),
    FavoriteLeague(78, "Bundesliga"),
    FavoriteLeague(61, "Ligue 1"),
    FavoriteLeague(333, "Ukrainian Premier League"),
)
