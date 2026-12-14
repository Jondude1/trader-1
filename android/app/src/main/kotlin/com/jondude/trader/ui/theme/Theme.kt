package com.jondude.trader.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

/**
 * A lab notebook at night: dark ink paper, brass for the strategy being tested,
 * sky blue for the plain buy-and-hold it has to beat.
 */
object Palette {
    val Ink = Color(0xFF141B26)
    val Surface = Color(0xFF1A2230)
    val Raised = Color(0xFF222C3D)
    val Rule = Color(0xFF2E3A4E)
    val Text = Color(0xFFE9E4D8)
    val Muted = Color(0xFFA2A9B6)
    val Faint = Color(0xFF6E7787)

    /** The strategy at normal costs. */
    val Brass = Color(0xFFE2B65C)

    /** The same strategy with every cost doubled: the line that has to win. */
    val BrassPale = Color(0xFFB59A62)

    /** Buy-and-hold, the benchmark. */
    val Sky = Color(0xFF7FA7D9)

    val Coral = Color(0xFFE46F6A)
    val Sage = Color(0xFF7DC4A0)
}

private val Colors = darkColorScheme(
    primary = Palette.Brass,
    onPrimary = Palette.Ink,
    primaryContainer = Color(0xFF3A3221),
    onPrimaryContainer = Palette.Brass,
    secondary = Palette.Sky,
    onSecondary = Palette.Ink,
    secondaryContainer = Color(0xFF243246),
    onSecondaryContainer = Palette.Text,
    tertiary = Palette.Sage,
    background = Palette.Ink,
    onBackground = Palette.Text,
    surface = Palette.Ink,
    onSurface = Palette.Text,
    surfaceVariant = Palette.Surface,
    onSurfaceVariant = Palette.Muted,
    surfaceContainerLowest = Palette.Ink,
    surfaceContainerLow = Palette.Surface,
    surfaceContainer = Palette.Surface,
    surfaceContainerHigh = Palette.Raised,
    surfaceContainerHighest = Palette.Raised,
    outline = Palette.Rule,
    outlineVariant = Palette.Rule,
    error = Palette.Coral,
    onError = Palette.Ink,
    errorContainer = Color(0xFF3B2226),
    onErrorContainer = Palette.Coral,
)

/** Serif for titles, like headings in a notebook; sans with even-width digits for numbers. */
val Serif = FontFamily.Serif
val Sans = FontFamily.SansSerif
const val TABULAR = "tnum"

private val Type = Typography(
    displaySmall = TextStyle(fontFamily = Serif, fontWeight = FontWeight.Normal, fontSize = 34.sp, lineHeight = 40.sp),
    headlineMedium = TextStyle(fontFamily = Serif, fontWeight = FontWeight.Normal, fontSize = 27.sp, lineHeight = 34.sp),
    headlineSmall = TextStyle(fontFamily = Serif, fontWeight = FontWeight.Normal, fontSize = 23.sp, lineHeight = 30.sp),
    titleLarge = TextStyle(fontFamily = Serif, fontWeight = FontWeight.Normal, fontSize = 21.sp, lineHeight = 27.sp),
    titleMedium = TextStyle(fontFamily = Serif, fontWeight = FontWeight.Medium, fontSize = 17.sp, lineHeight = 23.sp),
    titleSmall = TextStyle(fontFamily = Sans, fontWeight = FontWeight.Medium, fontSize = 14.sp, lineHeight = 20.sp),
    bodyLarge = TextStyle(fontFamily = Sans, fontSize = 16.sp, lineHeight = 24.sp),
    bodyMedium = TextStyle(fontFamily = Sans, fontSize = 14.sp, lineHeight = 21.sp),
    bodySmall = TextStyle(fontFamily = Sans, fontSize = 12.sp, lineHeight = 17.sp),
    labelLarge = TextStyle(fontFamily = Sans, fontWeight = FontWeight.Medium, fontSize = 14.sp, lineHeight = 20.sp),
    labelMedium = TextStyle(fontFamily = Sans, fontWeight = FontWeight.Medium, fontSize = 12.sp, lineHeight = 16.sp),
    labelSmall = TextStyle(fontFamily = Sans, fontWeight = FontWeight.Medium, fontSize = 11.sp, lineHeight = 15.sp),
)

/** Numbers that line up in columns. */
val Figures = TextStyle(fontFamily = Sans, fontFeatureSettings = TABULAR)

@Composable
fun TraderTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = Colors, typography = Type, content = content)
}
