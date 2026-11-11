package com.magicscore.app.ui.screens

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import com.magicscore.app.R
import com.magicscore.app.domain.SearchResult
import com.magicscore.app.domain.SearchResultType
import com.magicscore.app.ui.search.SearchUiState
import com.magicscore.app.ui.search.SearchFailure

@Composable fun SearchScreen(
    state: SearchUiState,
    onQuery: (String) -> Unit,
    onBack: () -> Unit,
    onResult: (SearchResult) -> Unit,
) {
    Column(Modifier.fillMaxSize().padding(12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            IconButton(onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, stringResource(R.string.back)) }
            Text(stringResource(R.string.search), style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold)
        }
        OutlinedTextField(
            value = state.query, onValueChange = onQuery,
            modifier = Modifier.fillMaxWidth(), singleLine = true,
            leadingIcon = { Icon(Icons.Default.Search, null) },
            label = { Text(stringResource(R.string.search_hint)) },
        )
        when {
            state.query.length < 2 -> Message(stringResource(R.string.search_minimum))
            state.loading -> Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.Center) { CircularProgressIndicator() }
            state.failure != null -> Message(stringResource(when (state.failure) {
                SearchFailure.EndpointMissing -> R.string.search_endpoint_missing
                SearchFailure.Server -> R.string.search_server_error
                SearchFailure.Timeout -> R.string.search_timeout
                SearchFailure.Network -> R.string.network_error
                SearchFailure.InvalidResponse -> R.string.search_invalid_response
            }))
            state.searched && state.results.isEmpty() -> Message(stringResource(R.string.search_empty))
            else -> LazyColumn(Modifier.fillMaxSize().padding(top = 8.dp)) {
                items(state.results, key = { "${it.type}-${it.id}" }) { item ->
                    Row(Modifier.fillMaxWidth().clickable { onResult(item) }.padding(vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        AsyncImage(item.image, null, Modifier.size(48.dp).padding(3.dp))
                        Column(Modifier.weight(1f)) {
                            Text(item.name, fontWeight = FontWeight.SemiBold)
                            Text(
                                stringResource(when (item.type) {
                                    SearchResultType.Team -> R.string.search_team
                                    SearchResultType.Player -> R.string.search_player
                                    SearchResultType.Competition -> R.string.search_competition
                                }) + item.subtitle?.let { " · $it" }.orEmpty(),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
            }
        }
    }
}
