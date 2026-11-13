package com.magicscore.app.ui.search

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import com.magicscore.app.data.SearchRepository
import com.magicscore.app.data.RepositoryException
import com.magicscore.app.domain.SearchResult
import java.net.SocketTimeoutException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.FlowPreview
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.debounce
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.mapLatest
import kotlinx.coroutines.launch

data class SearchUiState(
    val query: String = "",
    val loading: Boolean = false,
    val results: List<SearchResult> = emptyList(),
    val failure: SearchFailure? = null,
    val searched: Boolean = false,
) { val error: Boolean get() = failure != null }

enum class SearchFailure { EndpointMissing, Server, Timeout, Network, InvalidResponse }

@OptIn(FlowPreview::class, ExperimentalCoroutinesApi::class)
class SearchViewModel(private val repository: SearchRepository) : ViewModel() {
    private val queries = MutableStateFlow("")
    private val _uiState = MutableStateFlow(SearchUiState())
    val uiState: StateFlow<SearchUiState> = _uiState.asStateFlow()

    init {
        viewModelScope.launch {
            queries.debounce(350).distinctUntilChanged().mapLatest { query ->
                if (query.length < 2) return@mapLatest SearchUiState(query = query)
                _uiState.value = SearchUiState(query = query, loading = true)
                try {
                    SearchUiState(query, results = repository.search(query), searched = true)
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (failure: RepositoryException.Http) {
                    SearchUiState(query, failure = if (failure.statusCode == 404) {
                        SearchFailure.EndpointMissing
                    } else SearchFailure.Server, searched = true)
                } catch (failure: RepositoryException.Connectivity) {
                    SearchUiState(query, failure = if (failure.cause is SocketTimeoutException) {
                        SearchFailure.Timeout
                    } else SearchFailure.Network, searched = true)
                } catch (_: RepositoryException.MalformedResponse) {
                    SearchUiState(query, failure = SearchFailure.InvalidResponse, searched = true)
                } catch (_: Exception) {
                    SearchUiState(query, failure = SearchFailure.InvalidResponse, searched = true)
                }
            }.collect { _uiState.value = it }
        }
    }

    fun setQuery(value: String) {
        val normalized = value.take(64)
        queries.value = normalized
        _uiState.value = _uiState.value.copy(query = normalized, failure = null)
    }

    class Factory(private val repository: SearchRepository) : ViewModelProvider.Factory {
        @Suppress("UNCHECKED_CAST")
        override fun <T : ViewModel> create(modelClass: Class<T>): T = SearchViewModel(repository) as T
    }
}
