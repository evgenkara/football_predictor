package com.magicscore.app.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import com.magicscore.app.domain.LineupPlayer
import kotlin.math.roundToInt

@Composable
fun FormationPitch(
    players: List<LineupPlayer>,
    profilesEnabled: Boolean,
    onPlayer: (Long) -> Unit,
    modifier: Modifier = Modifier,
) {
    val positioned = players.filter { it.pitchX != null && it.pitchY != null }
    if (positioned.isEmpty()) return
    BoxWithConstraints(
        modifier.fillMaxWidth().height(390.dp).clip(RoundedCornerShape(18.dp))
            .background(Color(0xFF176B45)).border(1.dp, Color.White.copy(alpha = .55f), RoundedCornerShape(18.dp)),
    ) {
        Box(
            Modifier.align(Alignment.Center).fillMaxWidth().height(1.dp)
                .background(Color.White.copy(alpha = .45f)),
        )
        positioned.forEach { player ->
            val x = player.pitchX!!.coerceIn(0f, 100f) / 100f
            val y = player.pitchY!!.coerceIn(0f, 100f) / 100f
            val playerId = player.id
            val clickable = profilesEnabled && playerId != null
            Column(
                Modifier.offset {
                    IntOffset(
                        (constraints.maxWidth * x).roundToInt() - 34.dp.roundToPx(),
                        (constraints.maxHeight * y).roundToInt() - 24.dp.roundToPx(),
                    )
                }.then(if (clickable) Modifier.clickable { onPlayer(requireNotNull(playerId)) } else Modifier),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Box(
                    Modifier.size(32.dp).clip(CircleShape).background(MaterialTheme.colorScheme.primary),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(player.number?.toString() ?: "—", color = Color(0xFF071D17), fontWeight = FontWeight.Bold)
                }
                Text(
                    player.name.substringAfterLast(' '),
                    color = Color.White, style = MaterialTheme.typography.labelSmall,
                    textAlign = TextAlign.Center, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.fillMaxWidth(.19f),
                )
            }
        }
    }
}
