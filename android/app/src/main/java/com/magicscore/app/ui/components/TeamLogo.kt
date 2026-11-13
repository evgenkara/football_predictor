package com.magicscore.app.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import com.magicscore.app.data.remote.ApiConfig
import java.net.URI

/** Two exact canonical IDs with crests verified from the official PFL club pages.
 * This is a fallback for older backend responses that have no logo field. */
private val canonicalPflCrests = mapOf(
    672L to "https://pfl.ua/uploads/2607/02Yq_z3zZX5pDkGVgGY3HgnU-4koqXd2.png",
    718L to "https://pfl.ua/uploads/2507/iOcb2Z6mZGlM0TkexcqdWZBuPPXwWTCq.png",
)

internal fun effectiveTeamLogoUrl(url: String?, teamId: Long?, baseUrl: String): String? =
    teamId?.let(canonicalPflCrests::get) ?: normalizeTeamLogoUrl(url, baseUrl)

/**
 * Convert verified same-origin /static/ assets to absolute URLs for Coil.
 * Do not mistake arbitrary untrusted relative URLs for club media.
 */
internal fun normalizeTeamLogoUrl(url: String?, baseUrl: String): String? {
    val value = url?.trim()?.takeIf { it.isNotEmpty() } ?: return null
    return when {
        value.startsWith("https://") -> value
        value.startsWith("/static/") -> URI(baseUrl).resolve(value).toString()
        else -> null
    }
}

@Composable
fun TeamLogo(
    url: String?, name: String, dimension: Dp,
    modifier: Modifier = Modifier, teamId: Long? = null,
) {
    val locale = LocalConfiguration.current.locales[0]
    val model = effectiveTeamLogoUrl(url, teamId, ApiConfig.baseUrl)
    var loadFailed by remember(model) { mutableStateOf(false) }
    Box(
        modifier = modifier.size(dimension).clip(RoundedCornerShape(7.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant),
        contentAlignment = Alignment.Center,
    ) {
        if (model == null || loadFailed) {
            Text(
                name.take(1).uppercase(locale).ifBlank { "•" },
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.Bold,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        } else {
            AsyncImage(
                model = model,
                contentDescription = null,
                contentScale = ContentScale.Fit,
                onError = { loadFailed = true },
                modifier = Modifier.fillMaxSize().padding(2.dp),
            )
        }
    }
}
