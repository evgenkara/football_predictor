package com.magicscore.app.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.ReadOnlyComposable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.unit.dp

internal val LocalMagicscoreExtendedColors = staticCompositionLocalOf { DarkExtendedColors }

object MagicscoreThemeValues {
    val colors: MagicscoreExtendedColors
        @Composable
        @ReadOnlyComposable
        get() = LocalMagicscoreExtendedColors.current

    val spacing: MagicscoreSpacing
        @Composable
        @ReadOnlyComposable
        get() = LocalMagicscoreSpacing.current
}

private val MagicscoreShapes = Shapes(
    small = RoundedCornerShape(10.dp),
    medium = RoundedCornerShape(16.dp),
    large = RoundedCornerShape(24.dp),
)

@Composable
fun MagicscoreTheme(
    darkTheme: Boolean = true,
    content: @Composable () -> Unit,
) {
    // Dark-first is intentional for FP-012. The light scheme is ready for a future user setting.
    val useDarkColors = darkTheme || isSystemInDarkTheme()
    val colorScheme = if (useDarkColors) MagicscoreDarkColors else MagicscoreLightColors
    val extendedColors = if (useDarkColors) DarkExtendedColors else LightExtendedColors

    CompositionLocalProvider(
        LocalMagicscoreExtendedColors provides extendedColors,
        LocalMagicscoreSpacing provides MagicscoreSpacing(),
    ) {
        MaterialTheme(
            colorScheme = colorScheme,
            typography = MagicscoreTypography,
            shapes = MagicscoreShapes,
            content = content,
        )
    }
}
