package com.magicscore.app.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.unit.dp
import com.magicscore.app.domain.BackendHealth
import com.magicscore.app.ui.theme.MagicscoreThemeValues

@Composable
fun BackendStatus(
    status: BackendHealth,
    modifier: Modifier = Modifier,
) {
    val label = when (status) {
        BackendHealth.Checking -> "Checking"
        BackendHealth.Online -> "Online"
        BackendHealth.Offline -> "Offline"
    }
    val statusColor = when (status) {
        BackendHealth.Checking -> MaterialTheme.colorScheme.onSurfaceVariant
        BackendHealth.Online -> MagicscoreThemeValues.colors.success
        BackendHealth.Offline -> MaterialTheme.colorScheme.error
    }
    Surface(
        modifier = modifier.clearAndSetSemantics {
            contentDescription = "Backend status: $label"
        },
        color = MaterialTheme.colorScheme.surfaceVariant,
        shape = CircleShape,
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(MagicscoreThemeValues.spacing.small),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                modifier = Modifier
                    .size(8.dp)
                    .background(statusColor, CircleShape),
            )
            Text(
                text = label,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                style = MaterialTheme.typography.labelMedium,
            )
        }
    }
}
