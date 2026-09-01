package com.magicscore.app.ui.matches

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import com.magicscore.app.data.MatchesRepository
import com.magicscore.app.domain.BackendHealth
import com.magicscore.app.domain.TournamentGroup
import com.magicscore.app.domain.groupMatchesByTournament
import com.magicscore.app.domain.utcToday
import java.time.Clock
import java.time.LocalDate
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

data class MatchesUiState(
    val selectedDate: LocalDate,
    val content: MatchesContentState = MatchesContentState.Loading,
    val backendHealth: BackendHealth = BackendHealth.Checking,
)

sealed interface MatchesContentState {
    data object Loading : MatchesContentState

    data class Ready(val groups: List<TournamentGroup>) : MatchesContentState

    data object Empty : MatchesContentState

    data object Error : MatchesContentState
}

class MatchesViewModel(
    private val repository: MatchesRepository,
    private val clock: Clock = Clock.systemUTC(),
) : ViewModel() {
    private val _uiState = MutableStateFlow(MatchesUiState(selectedDate = utcToday(clock)))
    val uiState: StateFlow<MatchesUiState> = _uiState.asStateFlow()

    private var activeLoad: Job? = null
    private var loadGeneration = 0L

    init {
        checkHealth()
        loadDate(_uiState.value.selectedDate)
    }

    fun previousDay() = selectDate(_uiState.value.selectedDate.minusDays(1))

    fun nextDay() = selectDate(_uiState.value.selectedDate.plusDays(1))

    fun today() = selectDate(utcToday(clock))

    fun retry() = loadDate(_uiState.value.selectedDate)

    private fun selectDate(date: LocalDate) {
        loadDate(date)
    }

    private fun loadDate(date: LocalDate) {
        loadGeneration += 1
        val generation = loadGeneration
        activeLoad?.cancel()
        _uiState.value = _uiState.value.copy(
            selectedDate = date,
            content = MatchesContentState.Loading,
        )
        activeLoad = viewModelScope.launch {
            try {
                val matches = repository.getMatchesForDate(date)
                if (generation != loadGeneration || _uiState.value.selectedDate != date) return@launch
                _uiState.value = _uiState.value.copy(
                    content = if (matches.isEmpty()) {
                        MatchesContentState.Empty
                    } else {
                        MatchesContentState.Ready(groupMatchesByTournament(matches))
                    },
                )
            } catch (cancellation: CancellationException) {
                throw cancellation
            } catch (_: Exception) {
                if (generation != loadGeneration || _uiState.value.selectedDate != date) return@launch
                _uiState.value = _uiState.value.copy(content = MatchesContentState.Error)
            }
        }
    }

    private fun checkHealth() {
        viewModelScope.launch {
            val health = try {
                repository.checkHealth()
            } catch (cancellation: CancellationException) {
                throw cancellation
            } catch (_: Exception) {
                BackendHealth.Offline
            }
            _uiState.value = _uiState.value.copy(backendHealth = health)
        }
    }

    class Factory(
        private val repository: MatchesRepository,
        private val clock: Clock = Clock.systemUTC(),
    ) : ViewModelProvider.Factory {
        @Suppress("UNCHECKED_CAST")
        override fun <T : ViewModel> create(modelClass: Class<T>): T {
            require(modelClass.isAssignableFrom(MatchesViewModel::class.java))
            return MatchesViewModel(repository, clock) as T
        }
    }
}
