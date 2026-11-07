package com.magicscore.app.ui.matches

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import com.magicscore.app.data.MatchesRepository
import com.magicscore.app.domain.BackendHealth
import com.magicscore.app.domain.TournamentGroup
import java.time.Clock
import java.time.LocalDate
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

data class MatchesUiState(
    val selectedDate: LocalDate,
    val content: MatchesContentState = MatchesContentState.Loading,
    val backendHealth: BackendHealth = BackendHealth.Checking,
    val refreshing: Boolean = false,
)
sealed interface MatchesContentState {
    data object Loading : MatchesContentState
    data class Ready(val groups: List<TournamentGroup>) : MatchesContentState
    data object Empty : MatchesContentState
    data object Error : MatchesContentState
}

class MatchesViewModel(
    private val repository: MatchesRepository,
    private val clock: Clock = Clock.systemDefaultZone(),
) : ViewModel() {
    private val _uiState = MutableStateFlow(MatchesUiState(LocalDate.now(clock)))
    val uiState: StateFlow<MatchesUiState> = _uiState.asStateFlow()
    private var loadJob: Job? = null

    init {
        load(_uiState.value.selectedDate, silent = false)
    }

    fun selectDate(date: LocalDate) = load(date, false)
    fun previousDay() = load(_uiState.value.selectedDate.minusDays(1), false)
    fun nextDay() = load(_uiState.value.selectedDate.plusDays(1), false)
    fun today() = load(LocalDate.now(clock), false)
    fun retry() = load(_uiState.value.selectedDate, false)
    fun refresh() = load(_uiState.value.selectedDate, true)

    private fun load(date: LocalDate, silent: Boolean) {
        loadJob?.cancel()
        _uiState.value = _uiState.value.copy(
            selectedDate = date,
            content = if (silent) _uiState.value.content else MatchesContentState.Loading,
            refreshing = silent,
        )
        loadJob = viewModelScope.launch {
            try {
                val groups = repository.getMatchesForDate(date)
                _uiState.value = _uiState.value.copy(
                    content = if (groups.sumOf { it.matches.size } == 0) MatchesContentState.Empty
                    else MatchesContentState.Ready(groups),
                    backendHealth = BackendHealth.Online,
                    refreshing = false,
                )
            } catch (cancellation: CancellationException) {
                throw cancellation
            } catch (_: Exception) {
                _uiState.value = _uiState.value.copy(
                    content = if (silent) _uiState.value.content else MatchesContentState.Error,
                    backendHealth = BackendHealth.Offline,
                    refreshing = false,
                )
            }
        }
    }

    class Factory(private val repository: MatchesRepository) : ViewModelProvider.Factory {
        @Suppress("UNCHECKED_CAST")
        override fun <T : ViewModel> create(modelClass: Class<T>): T = MatchesViewModel(repository) as T
    }
}

/** Independent today-only state for the LIVE destination.
 *
 * Polling is explicitly started/stopped by the visible navigation entry, so
 * changing the calendar date cannot affect LIVE and hidden screens do no work.
 */
class LiveMatchesViewModel(
    private val repository: MatchesRepository,
    private val clock: Clock = Clock.systemDefaultZone(),
    private val pollIntervalMillis: Long = POLL_INTERVAL_MILLIS,
) : ViewModel() {
    private val _uiState = MutableStateFlow(MatchesUiState(LocalDate.now(clock)))
    val uiState: StateFlow<MatchesUiState> = _uiState.asStateFlow()
    private var pollingJob: Job? = null
    private var loadJob: Job? = null

    fun startUpdates() {
        if (pollingJob?.isActive == true) return
        load(silent = _uiState.value.content !is MatchesContentState.Loading)
        pollingJob = viewModelScope.launch {
            while (true) {
                delay(pollIntervalMillis)
                load(silent = true)
            }
        }
    }

    fun stopUpdates() {
        pollingJob?.cancel()
        pollingJob = null
        loadJob?.cancel()
        loadJob = null
        _uiState.value = _uiState.value.copy(refreshing = false)
    }

    fun retry() = load(silent = false)
    fun refresh() = load(silent = true)

    private fun load(silent: Boolean) {
        val today = LocalDate.now(clock)
        loadJob?.cancel()
        _uiState.value = _uiState.value.copy(
            selectedDate = today,
            content = if (silent) _uiState.value.content else MatchesContentState.Loading,
            refreshing = silent,
        )
        loadJob = viewModelScope.launch {
            try {
                val groups = repository.getMatchesForDate(today)
                _uiState.value = _uiState.value.copy(
                    selectedDate = today,
                    content = if (groups.sumOf { it.matches.size } == 0) MatchesContentState.Empty
                    else MatchesContentState.Ready(groups),
                    backendHealth = BackendHealth.Online,
                    refreshing = false,
                )
            } catch (cancellation: CancellationException) {
                throw cancellation
            } catch (_: Exception) {
                _uiState.value = _uiState.value.copy(
                    content = if (silent) _uiState.value.content else MatchesContentState.Error,
                    backendHealth = BackendHealth.Offline,
                    refreshing = false,
                )
            }
        }
    }

    class Factory(private val repository: MatchesRepository) : ViewModelProvider.Factory {
        @Suppress("UNCHECKED_CAST")
        override fun <T : ViewModel> create(modelClass: Class<T>): T = LiveMatchesViewModel(repository) as T
    }

    companion object { const val POLL_INTERVAL_MILLIS = 30_000L }
}
