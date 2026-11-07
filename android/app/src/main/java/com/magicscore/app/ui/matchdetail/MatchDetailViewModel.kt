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

    init {
        load(false)
        viewModelScope.launch {
            while (true) {
                delay(30_000)
                val ready = _uiState.value as? MatchDetailUiState.Ready
                if (ready?.detail?.match?.status == MatchStatus.Live) load(true)
            }
        }
    }

    fun retry() = load(false)
    fun refresh() = load(true)

    private fun load(silent: Boolean) {
        val matchId = id?.takeIf { it > 0 } ?: run {
            _uiState.value = MatchDetailUiState.NotFound
            return
        }
        val previous = _uiState.value as? MatchDetailUiState.Ready
        _uiState.value = if (silent && previous != null) previous.copy(refreshing = true) else MatchDetailUiState.Loading
        viewModelScope.launch {
            try {
                _uiState.value = when (val result = repository.getMatch(matchId)) {
                    LookupResult.NotFound -> MatchDetailUiState.NotFound
                    is LookupResult.Found -> MatchDetailUiState.Ready(result.value)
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
}
