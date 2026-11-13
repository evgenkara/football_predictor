package com.magicscore.app.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.PrimaryScrollableTabRow
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import com.magicscore.app.R
import com.magicscore.app.domain.PlayerCareer
import com.magicscore.app.domain.PlayerDetail
import com.magicscore.app.domain.PlayerSeason
import com.magicscore.app.ui.components.TeamLogo

private enum class PlayerTab(val title: Int) {
    SEASON(R.string.player_statistics), CAREER(R.string.player_career),
    TRANSFERS(R.string.player_transfers), INJURIES(R.string.player_injuries),
}

@Composable
fun PlayerProfileContent(detail: PlayerDetail, onBack: () -> Unit) {
    var currentTab by remember(detail.id) { mutableIntStateOf(0) }
    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(start = 6.dp, end = 16.dp, top = 8.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(onClick = onBack) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = stringResource(R.string.back))
            }
            Text(stringResource(R.string.player_profile), style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.Bold)
        }
        PlayerHero(detail)
        PrimaryScrollableTabRow(selectedTabIndex = currentTab, edgePadding = 8.dp) {
            PlayerTab.entries.forEachIndexed { index, tab ->
                Tab(
                    selected = currentTab == index, onClick = { currentTab = index },
                    text = { Text(stringResource(tab.title), maxLines = 1) },
                )
            }
        }
        when (PlayerTab.entries[currentTab]) {
            PlayerTab.SEASON -> SeasonList(detail.statisticsBySeason)
            PlayerTab.CAREER -> CareerList(detail.career)
            PlayerTab.TRANSFERS -> LazyColumn(
                Modifier.fillMaxSize(),
                contentPadding = androidx.compose.foundation.layout.PaddingValues(14.dp),
                verticalArrangement = Arrangement.spacedBy(9.dp),
            ) {
                if (detail.transfers.isEmpty()) item { EmptyPlayerSection() }
                items(detail.transfers) { transfer ->
                    PlayerRowCard(transfer.date, "${transfer.from}  →  ${transfer.to}", transfer.kind)
                }
            }
            PlayerTab.INJURIES -> LazyColumn(
                Modifier.fillMaxSize(),
                contentPadding = androidx.compose.foundation.layout.PaddingValues(14.dp),
                verticalArrangement = Arrangement.spacedBy(9.dp),
            ) {
                if (detail.injuries.isEmpty()) item { EmptyPlayerSection() }
                items(detail.injuries) { injury ->
                    PlayerRowCard(injury.date, injury.reason, injury.team)
                }
            }
        }
    }
}

@Composable
private fun PlayerHero(detail: PlayerDetail) {
    Card(
        Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        shape = RoundedCornerShape(18.dp),
    ) {
        Column(Modifier.padding(15.dp), verticalArrangement = Arrangement.spacedBy(11.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(15.dp)) {
                AsyncImage(
                    model = detail.photo, contentDescription = null,
                    contentScale = ContentScale.Crop,
                    modifier = Modifier.size(84.dp).clip(RoundedCornerShape(14.dp))
                        .background(MaterialTheme.colorScheme.surfaceVariant),
                )
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                    Text(detail.name, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold,
                        maxLines = 2, overflow = TextOverflow.Ellipsis)
                    detail.position?.takeIf { it.isNotBlank() }?.let {
                        Text(it, color = MaterialTheme.colorScheme.primary,
                            style = MaterialTheme.typography.bodyMedium)
                    }
                    Text(
                        listOfNotNull(detail.nationality?.takeIf { it.isNotBlank() },
                            detail.age?.takeIf { it.isNotBlank() }?.let {
                                stringResource(R.string.player_age_years, it)
                            }).joinToString(" · "),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            val bio = listOfNotNull(
                detail.shirtNumber?.takeIf { it.isNotBlank() }?.let {
                    stringResource(R.string.player_shirt_number) + ": " + it
                },
                detail.height?.takeIf { it.isNotBlank() }?.let {
                    stringResource(R.string.player_height) + ": " + it
                },
                detail.weight?.takeIf { it.isNotBlank() }?.let {
                    stringResource(R.string.player_weight) + ": " + it
                },
                detail.birthDate?.takeIf { it.isNotBlank() }?.let {
                    stringResource(R.string.player_birth_date) + ": " + it
                },
            )
            if (bio.isNotEmpty()) {
                Text(bio.joinToString("  ·  "), style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            detail.statisticsBySeason.firstOrNull()?.let { season ->
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Metric(season.appearances, stringResource(R.string.player_appearances), Modifier.weight(1f))
                    Metric(season.goals, stringResource(R.string.player_goals), Modifier.weight(1f))
                    Metric(season.minutes, stringResource(R.string.player_minutes), Modifier.weight(1f))
                }
            }
        }
    }
}

@Composable
private fun Metric(value: String?, label: String, modifier: Modifier = Modifier) {
    Column(
        modifier = modifier.clip(RoundedCornerShape(10.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant)
            .padding(horizontal = 6.dp, vertical = 9.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(3.dp),
    ) {
        Text(value?.takeIf { it.isNotBlank() } ?: "—",
            fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium)
        Text(label, style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1,
            overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun SeasonList(seasons: List<PlayerSeason>) = LazyColumn(
    Modifier.fillMaxSize(),
    contentPadding = androidx.compose.foundation.layout.PaddingValues(14.dp),
    verticalArrangement = Arrangement.spacedBy(9.dp),
) {
    if (seasons.isEmpty()) item { EmptyPlayerSection() }
    items(seasons) { season ->
        Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            shape = RoundedCornerShape(13.dp)) {
            Column(Modifier.fillMaxWidth().padding(14.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    listOfNotNull(season.year, season.team.takeIf { it.isNotBlank() })
                        .joinToString(" · "),
                    style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold,
                )
                Text(season.league, style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Metric(season.appearances, stringResource(R.string.player_appearances), Modifier.weight(1f))
                    Metric(season.goals, stringResource(R.string.player_goals), Modifier.weight(1f))
                    Metric(season.assists, stringResource(R.string.player_assists), Modifier.weight(1f))
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Metric(season.minutes, stringResource(R.string.player_minutes), Modifier.weight(1f))
                    Metric(season.rating, stringResource(R.string.player_rating), Modifier.weight(1f))
                    Metric(season.saves, stringResource(R.string.player_saves), Modifier.weight(1f))
                }
            }
        }
    }
}

@Composable
private fun CareerList(rows: List<PlayerCareer>) = LazyColumn(
    Modifier.fillMaxSize(),
    contentPadding = androidx.compose.foundation.layout.PaddingValues(14.dp),
    verticalArrangement = Arrangement.spacedBy(8.dp),
) {
    if (rows.isEmpty()) item { EmptyPlayerSection() }
    val sections = listOf("clubs", "national", "unclassified")
    for (section in sections) {
        val sectionRows = rows.filter { it.category == section }
        if (sectionRows.isNotEmpty()) {
            item("heading-$section") {
                Text(
                    stringResource(when (section) {
                        "clubs" -> R.string.player_clubs
                        "national" -> R.string.player_national
                        else -> R.string.player_unclassified
                    }),
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.padding(vertical = 8.dp),
                )
            }
            items(sectionRows) { row ->
                Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                    Row(Modifier.fillMaxWidth().padding(12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        TeamLogo(row.teamLogo, row.team, 28.dp)
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                            Text(row.team, style = MaterialTheme.typography.bodyMedium,
                                fontWeight = FontWeight.SemiBold)
                            Text(
                                row.period + " · " + row.source,
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Column(horizontalAlignment = Alignment.End) {
                            Text("${row.appearances ?: "—"} / ${row.goals ?: "—"}",
                                fontWeight = FontWeight.Bold)
                            Text(stringResource(R.string.player_career_column),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                }
            }
        }
    }
    if (rows.any { it.isPeriod }) item {
        Text(stringResource(R.string.player_period_note),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
private fun PlayerRowCard(date: String, title: String, subtitle: String) {
    Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        shape = RoundedCornerShape(12.dp)) {
        Column(Modifier.fillMaxWidth().padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(5.dp)) {
            Text(date, style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(title, fontWeight = FontWeight.SemiBold,
                style = MaterialTheme.typography.bodyMedium)
            if (subtitle.isNotBlank()) Text(subtitle, style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable private fun EmptyPlayerSection() {
    Text(
        stringResource(R.string.player_no_data),
        modifier = Modifier.padding(20.dp),
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}
