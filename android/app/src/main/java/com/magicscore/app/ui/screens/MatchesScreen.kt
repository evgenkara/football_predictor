package com.magicscore.app.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.magicscore.app.domain.TournamentGroup
import com.magicscore.app.domain.formatSelectedApiDate
import com.magicscore.app.ui.components.MatchCard
import com.magicscore.app.ui.matches.MatchesContentState
import com.magicscore.app.ui.matches.MatchesUiState
import com.magicscore.app.ui.theme.MagicscoreThemeValues

@Composable
fun MatchesScreen(
    state: MatchesUiState,
    onPreviousDay: () -> Unit,
    onToday: () -> Unit,
    onNextDay: () -> Unit,
    onRetry: () -> Unit,
    onMatchClick: (Long) -> Unit,
    modifier: Modifier = Modifier,
) {
    LazyColumn(
        modifier = modifier.fillMaxSize(),
        contentPadding = PaddingValues(
            horizontal = MagicscoreThemeValues.spacing.medium,
            vertical = MagicscoreThemeValues.spacing.large,
        ),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.large),
    ) {
        item(key = "heading") {
            Column(
                modifier = centeredContentModifier(),
                verticalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.small),
            ) {
                Text(
                    text = "Matches",
                    color = MaterialTheme.colorScheme.primary,
                    style = MaterialTheme.typography.labelMedium,
                )
                Text(
                    text = "Match Center",
                    color = MaterialTheme.colorScheme.onBackground,
                    style = MaterialTheme.typography.headlineMedium,
                )
                Text(
                    text = "Canonical Magicscore fixtures for the selected UTC date.",
                    color = MagicscoreThemeValues.colors.mutedText,
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
        }

        item(key = "date-controls") {
            DateControls(
                selectedDate = formatSelectedApiDate(state.selectedDate),
                onPreviousDay = onPreviousDay,
                onToday = onToday,
                onNextDay = onNextDay,
                modifier = centeredContentModifier(),
            )
        }

        when (val content = state.content) {
            MatchesContentState.Loading -> item(key = "loading") {
                StateCard(
                    title = "Loading matches",
                    message = "Fetching the selected day from Magicscore.",
                    modifier = centeredContentModifier(),
                    progress = true,
                )
            }
            MatchesContentState.Empty -> item(key = "empty") {
                StateCard(
                    title = "No matches for this date.",
                    message = "Choose another UTC date to continue.",
                    modifier = centeredContentModifier(),
                )
            }
            MatchesContentState.Error -> item(key = "error") {
                StateCard(
                    title = "Unable to load matches.",
                    message = "Check the connection and try again.",
                    modifier = centeredContentModifier(),
                    action = {
                        Button(onClick = onRetry) {
                            Text("Retry")
                        }
                    },
                )
            }
            is MatchesContentState.Ready -> items(
                items = content.groups,
                key = { it.tournament.id },
            ) { group ->
                TournamentSection(
                    group = group,
                    onMatchClick = onMatchClick,
                    modifier = centeredContentModifier(),
                )
            }
        }
    }
}

@Composable
private fun DateControls(
    selectedDate: String,
    onPreviousDay: () -> Unit,
    onToday: () -> Unit,
    onNextDay: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Card(
        modifier = modifier,
        colors = CardDefaults.cardColors(containerColor = MagicscoreThemeValues.colors.elevatedSurface),
        shape = MaterialTheme.shapes.large,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(MagicscoreThemeValues.spacing.medium),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.small),
        ) {
            Text(
                modifier = Modifier.semantics {
                    contentDescription = "Selected UTC date: $selectedDate"
                },
                text = selectedDate,
                color = MaterialTheme.colorScheme.onSurface,
                style = MaterialTheme.typography.titleMedium,
                textAlign = TextAlign.Center,
            )
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                OutlinedButton(
                    modifier = Modifier.semantics { contentDescription = "Previous UTC date" },
                    onClick = onPreviousDay,
                ) {
                    Text("Previous")
                }
                TextButton(onClick = onToday) {
                    Text("Today")
                }
                OutlinedButton(
                    modifier = Modifier.semantics { contentDescription = "Next UTC date" },
                    onClick = onNextDay,
                ) {
                    Text("Next")
                }
            }
        }
    }
}

@Composable
private fun TournamentSection(
    group: TournamentGroup,
    onMatchClick: (Long) -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier,
        verticalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.small),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                modifier = Modifier.weight(1f),
                text = group.tournament.name,
                color = MaterialTheme.colorScheme.onBackground,
                style = MaterialTheme.typography.titleMedium,
            )
            group.tournament.countryCode?.takeIf { it.isNotBlank() }?.let { countryCode ->
                Text(
                    text = countryCode,
                    color = MagicscoreThemeValues.colors.mutedText,
                    style = MaterialTheme.typography.labelMedium,
                )
            }
        }
        group.matches.forEach { match ->
            MatchCard(
                match = match,
                onClick = { onMatchClick(match.id) },
            )
        }
    }
}

@Composable
private fun StateCard(
    title: String,
    message: String,
    modifier: Modifier = Modifier,
    progress: Boolean = false,
    action: (@Composable () -> Unit)? = null,
) {
    Card(
        modifier = modifier,
        colors = CardDefaults.cardColors(containerColor = MagicscoreThemeValues.colors.elevatedSurface),
        shape = MaterialTheme.shapes.large,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(
                    horizontal = MagicscoreThemeValues.spacing.large,
                    vertical = MagicscoreThemeValues.spacing.extraLarge,
                ),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.small),
        ) {
            if (progress) {
                CircularProgressIndicator()
            }
            Text(
                text = title,
                color = MaterialTheme.colorScheme.onSurface,
                style = MaterialTheme.typography.titleMedium,
                textAlign = TextAlign.Center,
            )
            Text(
                text = message,
                color = MagicscoreThemeValues.colors.mutedText,
                style = MaterialTheme.typography.bodyMedium,
                textAlign = TextAlign.Center,
            )
            action?.invoke()
        }
    }
}

private fun centeredContentModifier(): Modifier = Modifier
    .fillMaxWidth()
    .widthIn(max = 960.dp)
