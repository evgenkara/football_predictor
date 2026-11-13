package com.magicscore.app.ui.matchdetail

import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.createSavedStateHandle
import androidx.lifecycle.viewModelScope
import com.magicscore.app.data.LookupResult
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.domain.MatchDetail
import com.magicscore.app.domain.MatchStatus
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

sealed interface MatchDetailUiState {
    data object Loading : MatchDetailUiState
    data class Ready(val detail: MatchDetail, val refreshing: Boolean = false) : MatchDetailUiState
    data object NotFound : MatchDetailUiState
    data object Error : MatchDetailUiState
}

class MatchDetailViewModel(
    savedStateHandle: SavedStateHandle,
    private val repository: MatchDetailRepository,
) : ViewModel() {
    private val id = savedStateHandle.get<String>("id")?.toLongOrNull()
    private val _uiState = MutableStateFlow<MatchDetailUiState>(MatchDetailUiState.Loading)
    val uiState: StateFlow<MatchDetailUiState> = _uiState.asStateFlow()
    private var pollingJob: Job? = null
    private var loadJob: Job? = null

    init {
        load(false)
    }

    fun retry() = load(false)
    fun refresh() = load(true)

    fun startUpdates() {
        if (pollingJob?.isActive == true) return
        if (_uiState.value !is MatchDetailUiState.Loading) load(true)
        pollingJob = viewModelScope.launch {
            while (true) {
                delay(POLL_INTERVAL_MILLIS)
                val status = (_uiState.value as? MatchDetailUiState.Ready)?.detail?.match?.status
                if (status == MatchStatus.Live || status == MatchStatus.Scheduled) load(true)
            }
        }
    }

    fun stopUpdates() {
        pollingJob?.cancel()
        pollingJob = null
        loadJob?.cancel()
        loadJob = null
        val ready = _uiState.value as? MatchDetailUiState.Ready
        if (ready != null) _uiState.value = ready.copy(refreshing = false)
    }

    private fun load(silent: Boolean) {
        val matchId = id?.takeIf { it > 0 } ?: run {
            _uiState.value = MatchDetailUiState.NotFound
            return
        }
        val previous = _uiState.value as? MatchDetailUiState.Ready
        _uiState.value = if (silent && previous != null) previous.copy(refreshing = true) else MatchDetailUiState.Loading
        loadJob?.cancel()
        loadJob = viewModelScope.launch {
            try {
                _uiState.value = when (val result = repository.getMatch(matchId)) {
                    LookupResult.NotFound -> MatchDetailUiState.NotFound
                    is LookupResult.Found -> {
                        var analysisLoadFailed = false
                        val analysis = try {
                            (repository.getAnalysis(matchId) as? LookupResult.Found)?.value
                        } catch (cancel: CancellationException) {
                            throw cancel
                        } catch (_: Exception) {
                            analysisLoadFailed = true
                            null
                        }
                        MatchDetailUiState.Ready(result.value.copy(
                            analysis = analysis,
                            analysisLoadFailed = analysisLoadFailed,
                        ))
                    }
                }
            } catch (cancellation: CancellationException) {
                throw cancellation
            } catch (_: Exception) {
                _uiState.value = previous ?: MatchDetailUiState.Error
            }
        }
    }

    class Factory(private val repository: MatchDetailRepository) : ViewModelProvider.Factory {
        @Suppress("UNCHECKED_CAST")
        override fun <T : ViewModel> create(
            modelClass: Class<T>, extras: androidx.lifecycle.viewmodel.CreationExtras,
        ): T = MatchDetailViewModel(extras.createSavedStateHandle(), repository) as T
    }

    companion object { const val POLL_INTERVAL_MILLIS = 30_000L }
}
