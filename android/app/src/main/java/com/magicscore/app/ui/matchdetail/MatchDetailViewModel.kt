package com.magicscore.app.ui.matchdetail

import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.createSavedStateHandle
import androidx.lifecycle.viewModelScope
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.data.MatchLookupResult
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.domain.OfficialPrediction
import com.magicscore.app.domain.PredictionAvailability
import com.magicscore.app.domain.MatchStatistics
import com.magicscore.app.domain.StatisticsAvailability
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.supervisorScope

data class MatchDetailUiState(
    val primary: PrimaryMatchState = PrimaryMatchState.Loading,
    val statistics: StatisticsSectionState = StatisticsSectionState.Loading,
    val prediction: PredictionSectionState = PredictionSectionState.Loading,
)

sealed interface PrimaryMatchState {
    data object Loading : PrimaryMatchState
    data class Ready(val match: MatchSummary) : PrimaryMatchState
    data object NotFound : PrimaryMatchState
    data object Error : PrimaryMatchState
    data object InvalidId : PrimaryMatchState
}

sealed interface StatisticsSectionState {
    data object Loading : StatisticsSectionState
    data class Available(val statistics: MatchStatistics) : StatisticsSectionState
    data object Unavailable : StatisticsSectionState
    data object Error : StatisticsSectionState
}

sealed interface PredictionSectionState {
    data object Loading : PredictionSectionState
    data class Available(val prediction: OfficialPrediction) : PredictionSectionState
    data object Unavailable : PredictionSectionState
    data object Error : PredictionSectionState
}

class MatchDetailViewModel(
    savedStateHandle: SavedStateHandle,
    private val repository: MatchDetailRepository,
) : ViewModel() {
    private val matchId = savedStateHandle.get<String>(MATCH_ID_KEY)
        ?.toLongOrNull()
        ?.takeIf { it > 0 }

    private val _uiState = MutableStateFlow(MatchDetailUiState())
    val uiState: StateFlow<MatchDetailUiState> = _uiState.asStateFlow()

    private var primaryJob: Job? = null
    private var statisticsJob: Job? = null
    private var predictionJob: Job? = null
    private var primaryGeneration = 0L
    private var statisticsGeneration = 0L
    private var predictionGeneration = 0L

    init {
        if (matchId == null) {
            _uiState.value = _uiState.value.copy(primary = PrimaryMatchState.InvalidId)
        } else {
            loadPrimary()
        }
    }

    fun retryPrimary() {
        if (matchId != null) loadPrimary()
    }

    fun retryStatistics() {
        if (matchId != null && _uiState.value.primary is PrimaryMatchState.Ready) {
            startStatisticsLoad(matchId)
        }
    }

    fun retryPrediction() {
        if (matchId != null && _uiState.value.primary is PrimaryMatchState.Ready) {
            startPredictionLoad(matchId)
        }
    }

    private fun loadPrimary() {
        val id = requireNotNull(matchId)
        primaryGeneration += 1
        val generation = primaryGeneration
        primaryJob?.cancel()
        statisticsJob?.cancel()
        predictionJob?.cancel()
        statisticsGeneration += 1
        predictionGeneration += 1
        _uiState.value = MatchDetailUiState()

        primaryJob = viewModelScope.launch {
            val result = try {
                repository.getMatch(id)
            } catch (cancellation: CancellationException) {
                throw cancellation
            } catch (_: Exception) {
                if (generation == primaryGeneration) {
                    _uiState.value = _uiState.value.copy(primary = PrimaryMatchState.Error)
                }
                return@launch
            }
            if (generation != primaryGeneration) return@launch

            when (result) {
                MatchLookupResult.NotFound -> {
                    _uiState.value = _uiState.value.copy(primary = PrimaryMatchState.NotFound)
                }
                is MatchLookupResult.Found -> {
                    _uiState.value = _uiState.value.copy(primary = PrimaryMatchState.Ready(result.match))
                    supervisorScope {
                        statisticsJob = launch { loadStatistics(id, ++statisticsGeneration) }
                        predictionJob = launch { loadPrediction(id, ++predictionGeneration) }
                    }
                }
            }
        }
    }

    private fun startStatisticsLoad(id: Long) {
        statisticsJob?.cancel()
        statisticsGeneration += 1
        val generation = statisticsGeneration
        _uiState.value = _uiState.value.copy(statistics = StatisticsSectionState.Loading)
        statisticsJob = viewModelScope.launch { loadStatistics(id, generation) }
    }

    private fun startPredictionLoad(id: Long) {
        predictionJob?.cancel()
        predictionGeneration += 1
        val generation = predictionGeneration
        _uiState.value = _uiState.value.copy(prediction = PredictionSectionState.Loading)
        predictionJob = viewModelScope.launch { loadPrediction(id, generation) }
    }

    private suspend fun loadStatistics(id: Long, generation: Long) {
        val state = try {
            when (val result = repository.getStatistics(id)) {
                StatisticsAvailability.Unavailable -> StatisticsSectionState.Unavailable
                is StatisticsAvailability.Available -> StatisticsSectionState.Available(result.statistics)
            }
        } catch (cancellation: CancellationException) {
            throw cancellation
        } catch (_: Exception) {
            StatisticsSectionState.Error
        }
        if (generation == statisticsGeneration && _uiState.value.primary is PrimaryMatchState.Ready) {
            _uiState.value = _uiState.value.copy(statistics = state)
        }
    }

    private suspend fun loadPrediction(id: Long, generation: Long) {
        val state = try {
            when (val result = repository.getPrediction(id)) {
                PredictionAvailability.Unavailable -> PredictionSectionState.Unavailable
                is PredictionAvailability.Available -> PredictionSectionState.Available(result.prediction)
            }
        } catch (cancellation: CancellationException) {
            throw cancellation
        } catch (_: Exception) {
            PredictionSectionState.Error
        }
        if (generation == predictionGeneration && _uiState.value.primary is PrimaryMatchState.Ready) {
            _uiState.value = _uiState.value.copy(prediction = state)
        }
    }

    class Factory(
        private val repository: MatchDetailRepository,
    ) : ViewModelProvider.Factory {
        @Suppress("UNCHECKED_CAST")
        override fun <T : ViewModel> create(modelClass: Class<T>, extras: androidx.lifecycle.viewmodel.CreationExtras): T {
            require(modelClass.isAssignableFrom(MatchDetailViewModel::class.java))
            return MatchDetailViewModel(extras.createSavedStateHandle(), repository) as T
        }
    }

    companion object {
        const val MATCH_ID_KEY = "id"
    }
}
