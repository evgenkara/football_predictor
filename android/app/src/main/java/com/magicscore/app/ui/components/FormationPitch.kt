package com.magicscore.app.ui.components

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.BoxWithConstraintsScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.magicscore.app.domain.Lineup
import com.magicscore.app.domain.LineupPlayer
import kotlin.math.roundToInt

private val HomeColor = Color(0xFFAAF03A)
private val AwayColor = Color(0xFFE4C5FA)
private val FieldGreen = Color(0xFF126243)

/**
 * Provider grid is converted server-side into pitch_x (across the team)
 * and pitch_y (goalkeeper-to-striker progression). Mirror only progression
 * for the away half. Never invent coordinates for unavailable players.
 */
internal fun projectPitchPoint(player: LineupPlayer, home: Boolean): Pair<Float, Float>? {
    val across = player.pitchX ?: return null
    val depth = player.pitchY ?: return null
    if (!across.isFinite() || !depth.isFinite()) return null
    if (across !in 0f..100f || depth !in 0f..100f) return null
    val x = if (home) .08f + .42f * depth / 100f else .92f - .42f * depth / 100f
    val y = .10f + .80f * across / 100f
    return x to y
}

/** Both teams on ONE landscape field, readable in portrait mode. */
@Composable
fun FormationPitch(
    home: Lineup?,
    away: Lineup?,
    onPlayer: (Long) -> Unit,
    modifier: Modifier = Modifier,
) {
    val homePlayers = home?.starters.orEmpty().mapNotNull { p ->
        projectPitchPoint(p, home = true)?.let { p to it }
    }
    val awayPlayers = away?.starters.orEmpty().mapNotNull { p ->
        projectPitchPoint(p, home = false)?.let { p to it }
    }
    if (homePlayers.isEmpty() && awayPlayers.isEmpty()) return

    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text(
                "● ${home?.team.orEmpty()} · ${home?.formation.orEmpty()}",
                color = HomeColor, style = MaterialTheme.typography.labelMedium,
                maxLines = 1, modifier = Modifier.weight(1f),
            )
            Text(
                "${away?.team.orEmpty()} · ${away?.formation.orEmpty()} ●",
                color = AwayColor, style = MaterialTheme.typography.labelMedium,
                maxLines = 1, modifier = Modifier.weight(1f),
                textAlign = androidx.compose.ui.text.style.TextAlign.End,
            )
        }
        BoxWithConstraints(
            Modifier.fillMaxWidth().aspectRatio(1.55f).clip(RoundedCornerShape(14.dp))
                .background(FieldGreen)
                .border(1.dp, Color.White.copy(alpha = .6f), RoundedCornerShape(14.dp)),
        ) {
            Canvas(Modifier.matchParentSize()) {
                val lineColor = Color.White.copy(alpha = .52f)
                val w = size.width
                val h = size.height
                val thick = 1.dp.toPx()
                drawLine(lineColor, Offset(w / 2, 0f), Offset(w / 2, h), thick)
                drawCircle(lineColor, radius = h * .16f,
                    center = Offset(w / 2, h / 2), style = Stroke(thick))
                drawRect(lineColor, topLeft = Offset(0f, h * .25f),
                    size = Size(w * .15f, h * .50f), style = Stroke(thick))
                drawRect(lineColor, topLeft = Offset(w * .85f, h * .25f),
                    size = Size(w * .15f, h * .50f), style = Stroke(thick))
                drawRect(lineColor, topLeft = Offset(0f, h * .39f),
                    size = Size(w * .055f, h * .22f), style = Stroke(thick))
                drawRect(lineColor, topLeft = Offset(w * .945f, h * .39f),
                    size = Size(w * .055f, h * .22f), style = Stroke(thick))
                drawCircle(lineColor, radius = 2.dp.toPx(),
                    center = Offset(w / 2, h / 2))
            }
            for ((player, point) in homePlayers) {
                PitchMarker(player, point, HomeColor, home?.playersHaveApiIds == true, onPlayer)
            }
            for ((player, point) in awayPlayers) {
                PitchMarker(player, point, AwayColor, away?.playersHaveApiIds == true, onPlayer)
            }
        }
    }
}

@Composable
private fun BoxWithConstraintsScope.PitchMarker(
    player: LineupPlayer,
    point: Pair<Float, Float>,
    color: Color,
    apiIdsVerified: Boolean,
    onPlayer: (Long) -> Unit,
) {
    val id = player.id
    val canOpen = apiIdsVerified && id != null && id > 0
    Box(
        Modifier.offset {
            IntOffset(
                (constraints.maxWidth * point.first).roundToInt() - 11.dp.roundToPx(),
                (constraints.maxHeight * point.second).roundToInt() - 11.dp.roundToPx(),
            )
        }.size(22.dp).clip(CircleShape).background(color)
            .then(if (canOpen) Modifier.clickable { onPlayer(requireNotNull(id)) } else Modifier)
            .semantics { contentDescription = player.name },
        contentAlignment = Alignment.Center,
    ) {
        Text(player.number?.toString() ?: "•", fontSize = 10.sp,
            color = Color(0xFF102416), fontWeight = FontWeight.Bold,
            maxLines = 1)
    }
}
