package com.magicscore.app.ui.search

import com.magicscore.app.data.SearchRepository
import com.magicscore.app.domain.SearchResult
import com.magicscore.app.domain.SearchResultType
import com.magicscore.app.ui.MainDispatcherRule
import kotlinx.coroutines.delay
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.ExperimentalCoroutinesApi
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class SearchViewModelTest {
    @get:Rule val dispatcherRule = MainDispatcherRule()

    @Test fun `debounce cancels stale request and keeps latest results`() = runTest {
        val repository = object : SearchRepository {
            override suspend fun search(query: String): List<SearchResult> {
                delay(if (query == "ab") 1_000 else 10)
                return listOf(SearchResult(SearchResultType.Team, 1, query, null, null))
            }
        }
        val viewModel = SearchViewModel(repository)

        viewModel.setQuery("ab")
        advanceTimeBy(351)
        runCurrent()
        viewModel.setQuery("abc")
        advanceTimeBy(361)
        runCurrent()

        assertEquals("abc", viewModel.uiState.value.query)
        assertEquals("abc", viewModel.uiState.value.results.single().name)
    }
}
