package com.magicscore.app.ui.theme

import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Immutable
import androidx.compose.ui.graphics.Color

internal val MagicscoreDarkColors = darkColorScheme(
    primary = Color(0xFF38BDF8),
    onPrimary = Color(0xFF002A3A),
    secondary = Color(0xFFA78BFA),
    onSecondary = Color(0xFF211047),
    background = Color(0xFF07111F),
    onBackground = Color(0xFFF8FAFC),
    surface = Color(0xFF101B2D),
    onSurface = Color(0xFFF8FAFC),
    surfaceVariant = Color(0xFF17243A),
    onSurfaceVariant = Color(0xFF94A3B8),
    outline = Color(0xFF334155),
    error = Color(0xFFFB7185),
    onError = Color(0xFF3B0710),
)

internal val MagicscoreLightColors = lightColorScheme(
    primary = Color(0xFF0369A1),
    onPrimary = Color.White,
    secondary = Color(0xFF6D28D9),
    onSecondary = Color.White,
    background = Color(0xFFF4F7FB),
    onBackground = Color(0xFF0F172A),
    surface = Color.White,
    onSurface = Color(0xFF0F172A),
    surfaceVariant = Color(0xFFE2E8F0),
    onSurfaceVariant = Color(0xFF475569),
    outline = Color(0xFF94A3B8),
    error = Color(0xFFBE123C),
    onError = Color.White,
)

@Immutable
data class MagicscoreExtendedColors(
    val elevatedSurface: Color,
    val mutedText: Color,
    val success: Color,
    val warning: Color,
)

internal val DarkExtendedColors = MagicscoreExtendedColors(
    elevatedSurface = Color(0xFF17243A),
    mutedText = Color(0xFF94A3B8),
    success = Color(0xFF34D399),
    warning = Color(0xFFFBBF24),
)

internal val LightExtendedColors = MagicscoreExtendedColors(
    elevatedSurface = Color(0xFFE9EFF7),
    mutedText = Color(0xFF475569),
    success = Color(0xFF047857),
    warning = Color(0xFFB45309),
)
