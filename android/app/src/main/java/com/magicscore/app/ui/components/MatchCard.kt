package com.magicscore.app.ui.components

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.magicscore.app.domain.MatchStatus
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.domain.formatKickoffTime
import com.magicscore.app.ui.theme.MagicscoreThemeValues
import java.time.ZoneId
import java.util.Locale

@Composable
fun MatchCard(
    match: MatchSummary,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    zoneId: ZoneId = ZoneId.systemDefault(),
    locale: Locale = Locale.getDefault(),
) {
    val kickoff = formatKickoffTime(match, zoneId, locale)
    val showScore = match.status != MatchStatus.Scheduled && match.score.isComplete
    val scoreDescription = if (showScore) {
        ", score ${match.score.home} to ${match.score.away}"
    } else {
        ""
    }
    val description = buildString {
        append(match.homeTeam.name)
        append(" versus ")
        append(match.awayTeam.name)
        append(", ")
        append(match.status.label)
        append(scoreDescription)
        append(", kickoff ")
        append(kickoff)
    }

    Card(
        modifier = modifier
            .fillMaxWidth()
            .semantics(mergeDescendants = true) {
                contentDescription = description
            }
            .clickable(
                role = Role.Button,
                onClickLabel = "Open match detail",
                onClick = onClick,
            ),
        colors = CardDefaults.cardColors(
            containerColor = MaterialTheme.colorScheme.surface,
        ),
        shape = MaterialTheme.shapes.medium,
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(MagicscoreThemeValues.spacing.medium),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(
                modifier = Modifier.width(76.dp),
                verticalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.extraSmall),
            ) {
                Text(
                    text = if (match.status == MatchStatus.Scheduled) kickoff else match.status.compactLabel,
                    color = MaterialTheme.colorScheme.onSurface,
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = FontWeight.Bold,
                )
                StatusPill(match.status)
            }

            Column(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.small),
            ) {
                TeamName(match.homeTeam.name)
                TeamName(match.awayTeam.name)
            }

            Spacer(Modifier.width(MagicscoreThemeValues.spacing.small))
            Column(
                horizontalAlignment = Alignment.End,
                verticalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.small),
            ) {
                if (showScore) {
                    Text(
                        text = match.score.home.toString(),
                        color = MaterialTheme.colorScheme.onSurface,
                        style = MaterialTheme.typography.titleMedium,
                    )
                    Text(
                        text = match.score.away.toString(),
                        color = MaterialTheme.colorScheme.onSurface,
                        style = MaterialTheme.typography.titleMedium,
                    )
                } else {
                    Text(
                        text = "›",
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        style = MaterialTheme.typography.titleLarge,
                    )
                }
            }
        }
    }
}

@Composable
private fun TeamName(name: String) {
    Text(
        text = name,
        color = MaterialTheme.colorScheme.onSurface,
        style = MaterialTheme.typography.bodyLarge,
        maxLines = 2,
        overflow = TextOverflow.Ellipsis,
    )
}

@Composable
private fun StatusPill(status: MatchStatus) {
    val color = when (status) {
        MatchStatus.Live -> MaterialTheme.colorScheme.error
        MatchStatus.Finished -> MagicscoreThemeValues.colors.success
        MatchStatus.Postponed,
        MatchStatus.Interrupted,
        MatchStatus.Suspended,
        -> MagicscoreThemeValues.colors.warning
        else -> MaterialTheme.colorScheme.onSurfaceVariant
    }
    Surface(
        color = color.copy(alpha = 0.14f),
        shape = MaterialTheme.shapes.small,
    ) {
        Text(
            modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
            text = status.label,
            color = color,
            style = MaterialTheme.typography.labelMedium,
            maxLines = 1,
        )
    }
}
