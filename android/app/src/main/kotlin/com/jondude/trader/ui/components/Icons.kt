package com.jondude.trader.ui.components

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.path
import androidx.compose.ui.unit.dp

/** A banknote — a rectangle with a circle at its heart — for the Paper tab. */
val PaperIcon: ImageVector by lazy {
    ImageVector.Builder("Paper", 24.dp, 24.dp, 24f, 24f).apply {
        path(
            stroke = SolidColor(Color.Black),
            strokeLineWidth = 2f,
            strokeLineCap = StrokeCap.Round,
            strokeLineJoin = StrokeJoin.Round,
        ) {
            moveTo(3f, 7f)
            lineTo(21f, 7f)
            lineTo(21f, 17f)
            lineTo(3f, 17f)
            close()
        }
        path(
            stroke = SolidColor(Color.Black),
            strokeLineWidth = 2f,
            strokeLineCap = StrokeCap.Round,
            strokeLineJoin = StrokeJoin.Round,
        ) {
            moveTo(9.5f, 12f)
            arcTo(2.5f, 2.5f, 0f, false, true, 5f, 0f)
            arcTo(2.5f, 2.5f, 0f, false, true, -5f, 0f)
        }
    }.build()
}

/** Two equity lines over a baseline, the app's own mark, for the Results tab. */
val EquityIcon: ImageVector by lazy {
    ImageVector.Builder("Equity", 24.dp, 24.dp, 24f, 24f).apply {
        path(
            stroke = SolidColor(Color.Black),
            strokeLineWidth = 2f,
            strokeLineCap = StrokeCap.Round,
            strokeLineJoin = StrokeJoin.Round,
        ) {
            moveTo(3f, 20f)
            lineTo(21f, 20f)
        }
        path(
            stroke = SolidColor(Color.Black),
            strokeLineWidth = 2f,
            strokeLineCap = StrokeCap.Round,
            strokeLineJoin = StrokeJoin.Round,
        ) {
            moveTo(3f, 15f)
            lineTo(8f, 11f)
            lineTo(11f, 13f)
            lineTo(15f, 8f)
            lineTo(17f, 9.5f)
            lineTo(21f, 4f)
        }
    }.build()
}
