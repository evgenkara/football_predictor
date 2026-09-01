package com.magicscore.app.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.magicscore.app.domain.MatchStatus
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.domain.OfficialPrediction
import com.magicscore.app.domain.OverUnderProbabilities
import com.magicscore.app.domain.StatPair
import com.magicscore.app.ui.matchdetail.MatchDetailUiState
import com.magicscore.app.ui.matchdetail.PredictionSectionState
import com.magicscore.app.ui.matchdetail.PrimaryMatchState
import com.magicscore.app.ui.matchdetail.StatisticsSectionState
import com.magicscore.app.ui.theme.MagicscoreThemeValues
import java.text.NumberFormat
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.util.Locale

@Composable
fun MatchDetailScreen(
    state: MatchDetailUiState,
    onBack: () -> Unit,
    onRetryPrimary: () -> Unit,
    onRetryStatistics: () -> Unit,
    onRetryPrediction: () -> Unit,
    modifier: Modifier = Modifier,
) {
    LazyColumn(
        modifier = modifier.fillMaxSize(),
        contentPadding = PaddingValues(
            horizontal = MagicscoreThemeValues.spacing.medium,
            vertical = MagicscoreThemeValues.spacing.small,
        ),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.medium),
    ) {
        item(key = "detail-heading") {
            Row(
                modifier = centeredContentModifier(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                IconButton(
                    modifier = Modifier.semantics { contentDescription = "Back to matches" },
                    onClick = onBack,
                ) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = null)
                }
                Text(
                    modifier = Modifier
                        .weight(1f)
                        .semantics { heading() },
                    text = "Match Detail",
                    color = MaterialTheme.colorScheme.onBackground,
                    style = MaterialTheme.typography.headlineMedium,
                )
            }
        }

        when (val primary = state.primary) {
            PrimaryMatchState.Loading -> item("primary-loading") {
                MessageCard("Loading match…", progress = true)
            }
            PrimaryMatchState.NotFound -> item("primary-not-found") {
                MessageCard("Match not found.", actionLabel = "Back", onAction = onBack)
            }
            PrimaryMatchState.InvalidId -> item("primary-invalid") {
                MessageCard("Invalid match ID.", actionLabel = "Back", onAction = onBack)
            }
            PrimaryMatchState.Error -> item("primary-error") {
                MessageCard(
                    message = "Unable to load match.",
                    actionLabel = "Retry",
                    onAction = onRetryPrimary,
                )
            }
            is PrimaryMatchState.Ready -> {
                item("match-header") { MatchHeader(primary.match) }
                item("statistics") {
                    StatisticsSection(state.statistics, onRetryStatistics)
                }
                item("prediction") {
                    PredictionSection(primary.match, state.prediction, onRetryPrediction)
                }
            }
        }
    }
}

@Composable
private fun MatchHeader(match: MatchSummary) {
    DetailCard {
        Text(
            text = listOfNotNull(
                match.tournament.name,
                match.tournament.countryCode?.takeIf { it.isNotBlank() },
            ).joinToString(" · "),
            color = MaterialTheme.colorScheme.primary,
            style = MaterialTheme.typography.labelMedium,
        )
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.small),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            TeamHeader(match.homeTeam.name, Modifier.weight(1f), TextAlign.Start)
            Text(
                text = displayScore(match),
                color = MaterialTheme.colorScheme.onSurface,
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold,
                textAlign = TextAlign.Center,
            )
            TeamHeader(match.awayTeam.name, Modifier.weight(1f), TextAlign.End)
        }
        Text(
            text = match.status.label,
            color = MaterialTheme.colorScheme.onSurface,
            style = MaterialTheme.typography.titleMedium,
            textAlign = TextAlign.Center,
            modifier = Modifier.fillMaxWidth(),
        )
        Text(
            text = formatLocalDateTime(match.kickoff),
            color = MagicscoreThemeValues.colors.mutedText,
            style = MaterialTheme.typography.bodyMedium,
            textAlign = TextAlign.Center,
            modifier = Modifier.fillMaxWidth(),
        )
        Text(
            text = "${match.season.name} · Match #${match.id}",
            color = MagicscoreThemeValues.colors.mutedText,
            style = MaterialTheme.typography.labelMedium,
            textAlign = TextAlign.Center,
            modifier = Modifier.fillMaxWidth(),
        )
    }
}

@Composable
private fun TeamHeader(name: String, modifier: Modifier, textAlign: TextAlign) {
    Text(
        modifier = modifier,
        text = name,
        color = MaterialTheme.colorScheme.onSurface,
        style = MaterialTheme.typography.titleMedium,
        textAlign = textAlign,
        maxLines = 3,
        overflow = TextOverflow.Ellipsis,
    )
}

@Composable
private fun StatisticsSection(state: StatisticsSectionState, onRetry: () -> Unit) {
    SectionHeading("Statistics")
    when (state) {
        StatisticsSectionState.Loading -> MessageCard("Loading statistics…", progress = true)
        StatisticsSectionState.Unavailable -> MessageCard("Statistics not available.")
        StatisticsSectionState.Error -> MessageCard(
            "Unable to load statistics.",
            actionLabel = "Retry statistics",
            onAction = onRetry,
        )
        is StatisticsSectionState.Available -> DetailCard {
            StatisticTableHeader()
            StatisticRow("xG", state.statistics.expectedGoals, ::formatDecimal)
            StatisticRow("Shots", state.statistics.shots.total, ::formatCount)
            StatisticRow("On target", state.statistics.shots.onTarget, ::formatCount)
            StatisticRow("Off target", state.statistics.shots.offTarget, ::formatCount)
            StatisticRow("Blocked", state.statistics.shots.blocked, ::formatCount)
            StatisticRow("Inside box", state.statistics.shots.insideBox, ::formatCount)
            StatisticRow("Outside box", state.statistics.shots.outsideBox, ::formatCount)
            StatisticRow("Possession", state.statistics.possession, ::formatPercentValue)
            StatisticRow("Corners", state.statistics.corners, ::formatCount)
            StatisticRow("Offsides", state.statistics.offsides, ::formatCount)
            StatisticRow("Fouls", state.statistics.fouls, ::formatCount)
            StatisticRow("Yellow cards", state.statistics.cards.yellow, ::formatCount)
            StatisticRow("Red cards", state.statistics.cards.red, ::formatCount)
            StatisticRow("Saves", state.statistics.goalkeeping.saves, ::formatCount)
            StatisticRow("Goals prevented", state.statistics.goalkeeping.goalsPrevented, ::formatDecimal)
            StatisticRow("Passes", state.statistics.passing.total, ::formatCount)
            StatisticRow("Accurate passes", state.statistics.passing.accurate, ::formatCount)
            StatisticRow("Pass accuracy", state.statistics.passing.accuracyPercent, ::formatPercentValue)
        }
    }
}

@Composable
private fun StatisticTableHeader() {
    Row(Modifier.fillMaxWidth()) {
        Text("Home", Modifier.weight(1f), color = MagicscoreThemeValues.colors.mutedText)
        Text("Metric", Modifier.weight(1.4f), textAlign = TextAlign.Center, color = MagicscoreThemeValues.colors.mutedText)
        Text("Away", Modifier.weight(1f), textAlign = TextAlign.End, color = MagicscoreThemeValues.colors.mutedText)
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outline)
}

@Composable
private fun <T> StatisticRow(label: String, pair: StatPair<T>, formatter: (T?) -> String) {
    val home = formatter(pair.home)
    val away = formatter(pair.away)
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .semantics(mergeDescendants = true) {
                contentDescription = "$label, home $home, away $away"
            },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(home, Modifier.weight(1f), color = MaterialTheme.colorScheme.onSurface)
        Text(
            label,
            Modifier.weight(1.4f),
            color = MagicscoreThemeValues.colors.mutedText,
            textAlign = TextAlign.Center,
            style = MaterialTheme.typography.bodyMedium,
        )
        Text(away, Modifier.weight(1f), color = MaterialTheme.colorScheme.onSurface, textAlign = TextAlign.End)
    }
}

@Composable
private fun PredictionSection(
    match: MatchSummary,
    state: PredictionSectionState,
    onRetry: () -> Unit,
) {
    SectionHeading("Magicscore Prediction")
    when (state) {
        PredictionSectionState.Loading -> MessageCard("Loading official prediction…", progress = true)
        PredictionSectionState.Unavailable -> MessageCard("No official Magicscore prediction available.")
        PredictionSectionState.Error -> MessageCard(
            "Unable to load prediction.",
            actionLabel = "Retry prediction",
            onAction = onRetry,
        )
        is PredictionSectionState.Available -> PredictionContent(match, state.prediction)
    }
}

@Composable
private fun PredictionContent(match: MatchSummary, prediction: OfficialPrediction) {
    DetailCard {
        prediction.matchResult?.let {
            MarketHeading("Match result")
            ProbabilityRow(match.homeTeam.name, it.home)
            ProbabilityRow("Draw", it.draw)
            ProbabilityRow(match.awayTeam.name, it.away)
        }
        prediction.totalGoals?.takeIf { it.isNotEmpty() }?.let { lines ->
            MarketHeading("Total goals")
            lines.sortedLines().forEach { (line, probabilities) ->
                ProbabilityRow("Over $line", probabilities.over)
                ProbabilityRow("Under $line", probabilities.under)
            }
        }
        prediction.bothTeamsToScore?.let {
            MarketHeading("Both teams to score")
            ProbabilityRow("Yes", it.yes)
            ProbabilityRow("No", it.no)
        }
        prediction.teamTotals?.home?.takeIf { it.isNotEmpty() }?.let { lines ->
            MarketHeading("${match.homeTeam.name} team total")
            TeamTotalRows(match.homeTeam.name, lines)
        }
        prediction.teamTotals?.away?.takeIf { it.isNotEmpty() }?.let { lines ->
            MarketHeading("${match.awayTeam.name} team total")
            TeamTotalRows(match.awayTeam.name, lines)
        }
        if (
            prediction.matchResult == null &&
            prediction.totalGoals.isNullOrEmpty() &&
            prediction.bothTeamsToScore == null &&
            prediction.teamTotals?.home.isNullOrEmpty() &&
            prediction.teamTotals?.away.isNullOrEmpty()
        ) {
            Text("No supported prediction markets in this response.")
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outline)
        Text(
            text = "Generated ${formatLocalDateTime(prediction.generatedAt)}",
            color = MagicscoreThemeValues.colors.mutedText,
            style = MaterialTheme.typography.labelMedium,
        )
    }
}

@Composable
private fun TeamTotalRows(teamName: String, lines: Map<String, OverUnderProbabilities>) {
    lines.sortedLines().forEach { (line, probabilities) ->
        ProbabilityRow("$teamName over $line", probabilities.over)
        ProbabilityRow("$teamName under $line", probabilities.under)
    }
}

@Composable
private fun MarketHeading(title: String) {
    Text(
        modifier = Modifier.semantics { heading() },
        text = title,
        color = MaterialTheme.colorScheme.primary,
        style = MaterialTheme.typography.labelMedium,
    )
}

@Composable
private fun ProbabilityRow(label: String, probability: Double) {
    val percentage = formatProbability(probability)
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .semantics(mergeDescendants = true) {
                contentDescription = "$label, $percentage probability"
            },
        horizontalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.small),
    ) {
        Text(
            modifier = Modifier.weight(1f),
            text = label,
            color = MaterialTheme.colorScheme.onSurface,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        Text(
            text = percentage,
            color = MaterialTheme.colorScheme.onSurface,
            fontWeight = FontWeight.Bold,
        )
    }
}

@Composable
private fun SectionHeading(text: String) {
    Text(
        modifier = centeredContentModifier().semantics { heading() },
        text = text,
        color = MaterialTheme.colorScheme.onBackground,
        style = MaterialTheme.typography.titleLarge,
    )
}

@Composable
private fun DetailCard(content: @Composable ColumnScope.() -> Unit) {
    Card(
        modifier = centeredContentModifier(),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        shape = MaterialTheme.shapes.large,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(MagicscoreThemeValues.spacing.medium),
            verticalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.small),
            content = content,
        )
    }
}

@Composable
private fun MessageCard(
    message: String,
    progress: Boolean = false,
    actionLabel: String? = null,
    onAction: (() -> Unit)? = null,
) {
    Card(
        modifier = centeredContentModifier(),
        colors = CardDefaults.cardColors(containerColor = MagicscoreThemeValues.colors.elevatedSurface),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(MagicscoreThemeValues.spacing.large),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.small),
        ) {
            if (progress) CircularProgressIndicator()
            Text(message, textAlign = TextAlign.Center, color = MaterialTheme.colorScheme.onSurface)
            if (actionLabel != null && onAction != null) {
                Button(onClick = onAction) { Text(actionLabel) }
            }
        }
    }
}

private fun displayScore(match: MatchSummary): String = when {
    match.status == MatchStatus.Scheduled -> "vs"
    match.score.isComplete -> "${match.score.home} : ${match.score.away}"
    else -> "—"
}

private fun formatCount(value: Int?): String = value?.toString() ?: "—"

private fun formatDecimal(value: Double?): String = value?.let {
    NumberFormat.getNumberInstance().apply { maximumFractionDigits = 2 }.format(it)
} ?: "—"

private fun formatPercentValue(value: Double?): String = value?.let {
    NumberFormat.getNumberInstance().apply { maximumFractionDigits = 1 }.format(it) + "%"
} ?: "—"

private fun formatProbability(value: Double): String = NumberFormat.getPercentInstance().apply {
    minimumFractionDigits = 0
    maximumFractionDigits = 1
}.format(value)

private fun formatLocalDateTime(instant: java.time.Instant): String = DateTimeFormatter
    .ofLocalizedDateTime(FormatStyle.MEDIUM, FormatStyle.SHORT)
    .withLocale(Locale.getDefault())
    .withZone(ZoneId.systemDefault())
    .format(instant)

private fun Map<String, OverUnderProbabilities>.sortedLines() = entries.sortedWith(
    compareBy<Map.Entry<String, OverUnderProbabilities>>(
        { it.key.toDoubleOrNull() ?: Double.POSITIVE_INFINITY },
        { it.key },
    ),
)

private fun centeredContentModifier(): Modifier = Modifier
    .fillMaxWidth()
    .widthIn(max = 960.dp)
