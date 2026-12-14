package com.jondude.trader.ui.components

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.jondude.trader.core.Curve
import com.jondude.trader.core.Format
import com.jondude.trader.core.Series
import com.jondude.trader.ui.theme.Palette
import com.jondude.trader.ui.theme.TABULAR
import kotlin.math.ln
import kotlin.math.max

private val AxisText = TextStyle(color = Palette.Faint, fontSize = 10.sp, fontFeatureSettings = TABULAR)
private val PlotPadTop = 8.dp
private val PlotPadBottom = 18.dp

/** Map a fraction along the x axis to a curve index. */
private fun indexFor(x: Float, width: Float, size: Int): Int = Series.indexAt(x / max(width, 1f), size)

private fun Modifier.scrub(size: Int, onSelect: (Int?) -> Unit): Modifier =
    this
        .pointerInput(size) {
            detectTapGestures(
                onPress = { o ->
                    onSelect(indexFor(o.x, this.size.width.toFloat(), size))
                    tryAwaitRelease()
                    onSelect(null)
                },
            )
        }
        .pointerInput(size) {
            detectHorizontalDragGestures(
                onDragStart = { o -> onSelect(indexFor(o.x, this.size.width.toFloat(), size)) },
                onDragEnd = { onSelect(null) },
                onDragCancel = { onSelect(null) },
                onHorizontalDrag = { change, _ -> onSelect(indexFor(change.position.x, this.size.width.toFloat(), size)) },
            )
        }

/**
 * The strategy's equity against buy-and-hold: the one picture that says whether
 * the idea earned its keep. Touch and slide to read any day.
 */
@Composable
fun EquityChart(
    curve: Curve,
    logScale: Boolean,
    selected: Int?,
    onSelect: (Int?) -> Unit,
    modifier: Modifier = Modifier,
    height: Dp = 232.dp,
) {
    val measurer = rememberTextMeasurer()
    val prepared = remember(curve, logScale) {
        fun t(v: Double) = if (logScale) ln(max(v, 1e-9)) else v
        val s = curve.strategy.map(::t)
        val s2 = curve.strategy2x.map(::t)
        val b = curve.buyAndHold.map(::t)
        val (lo0, hi0) = Series.range(s, s2, b)
        val pad = (hi0 - lo0) * 0.04
        val lo = lo0 - pad
        val hi = hi0 + pad
        val ticks = if (logScale) {
            Series.logTicks(kotlin.math.exp(lo), kotlin.math.exp(hi), 4).map { it to ln(it) }
        } else {
            Series.niceTicks(lo, hi, 4).map { it to it }
        }
        Prepared(listOf(b, s2, s), lo, hi, ticks, Series.yearMarks(curve.dates, 5))
    }
    Canvas(
        modifier
            .fillMaxWidth()
            .height(height)
            .semantics { contentDescription = "Growth of the strategy against buy-and-hold" }
            .scrub(curve.size, onSelect),
    ) {
        val top = PlotPadTop.toPx()
        val plotH = size.height - top - PlotPadBottom.toPx()
        fun y(v: Double) = (top + plotH * (1 - (v - prepared.lo) / (prepared.hi - prepared.lo))).toFloat()
        fun x(i: Int) = if (curve.size <= 1) 0f else size.width * i / (curve.size - 1)

        grid(prepared.ticks.map { (raw, v) -> Format.compactMoney(raw) to y(v) }, measurer)
        years(prepared.years, ::x, size, measurer)

        val colors = listOf(Palette.Sky, Palette.BrassPale, Palette.Brass)
        val widths = listOf(1.6.dp, 1.4.dp, 2.2.dp)
        prepared.series.forEachIndexed { k, series ->
            val effect = if (k == 1) PathEffect.dashPathEffect(floatArrayOf(6.dp.toPx(), 4.dp.toPx())) else null
            drawPath(
                linePath(series, ::x, ::y),
                colors[k],
                style = Stroke(widths[k].toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round, pathEffect = effect),
            )
        }
        selected?.let { i -> marker(x(i), top, plotH, prepared.series.mapIndexed { k, s -> y(s[i]) to colors[k] }) }
    }
}

/** How far below its last high each line sits: the pain you'd have sat through. */
@Composable
fun DrawdownChart(
    curve: Curve,
    capital: Double,
    selected: Int?,
    onSelect: (Int?) -> Unit,
    modifier: Modifier = Modifier,
    height: Dp = 120.dp,
) {
    val measurer = rememberTextMeasurer()
    val prepared = remember(curve) {
        val s = Series.drawdown(curve.strategy, capital)
        val b = Series.drawdown(curve.buyAndHold, capital)
        val lo = minOf(Series.range(s, b).first, -0.01) * 1.06
        Prepared(listOf(b, s), lo, 0.0, Series.niceTicks(lo, 0.0, 3).map { it to it }, emptyList())
    }
    Canvas(
        modifier
            .fillMaxWidth()
            .height(height)
            .semantics { contentDescription = "Drawdowns of the strategy and of buy-and-hold" }
            .scrub(curve.size, onSelect),
    ) {
        val top = PlotPadTop.toPx()
        val plotH = size.height - top - 6.dp.toPx()
        fun y(v: Double) = (top + plotH * (v - prepared.hi) / (prepared.lo - prepared.hi)).toFloat()
        fun x(i: Int) = if (curve.size <= 1) 0f else size.width * i / (curve.size - 1)

        grid(prepared.ticks.map { (raw, v) -> Format.pct(raw, 0) to y(v) }, measurer)
        val (bh, strat) = prepared.series
        val area = linePath(strat, ::x, ::y).apply {
            lineTo(x(strat.lastIndex), y(0.0))
            lineTo(0f, y(0.0))
            close()
        }
        drawPath(area, Palette.Coral.copy(alpha = 0.22f))
        drawPath(linePath(strat, ::x, ::y), Palette.Coral, style = Stroke(1.6.dp.toPx(), join = StrokeJoin.Round))
        drawPath(linePath(bh, ::x, ::y), Palette.Sky.copy(alpha = 0.85f), style = Stroke(1.2.dp.toPx(), join = StrokeJoin.Round))
        selected?.let { i ->
            marker(x(i), top, plotH, listOf(y(bh[i]) to Palette.Sky, y(strat[i]) to Palette.Coral))
        }
    }
}

/** A thumbnail of the equity chart for lists: strategy over buy-and-hold, no axes. */
@Composable
fun Sparkline(curve: Curve, modifier: Modifier = Modifier) {
    val prepared = remember(curve) {
        val s = curve.strategy.map { ln(max(it, 1e-9)) }
        val b = curve.buyAndHold.map { ln(max(it, 1e-9)) }
        val (lo, hi) = Series.range(s, b)
        Triple(b, s, lo to hi)
    }
    Canvas(modifier.semantics { contentDescription = "Equity thumbnail" }) {
        val (b, s, r) = prepared
        val (lo, hi) = r
        fun y(v: Double) = (size.height * (1 - (v - lo) / (hi - lo))).toFloat()
        fun x(i: Int) = if (s.size <= 1) 0f else size.width * i / (s.size - 1)
        drawPath(linePath(b, ::x, ::y), Palette.Sky.copy(alpha = 0.8f), style = Stroke(1.2.dp.toPx()))
        drawPath(linePath(s, ::x, ::y), Palette.Brass, style = Stroke(1.8.dp.toPx(), join = StrokeJoin.Round))
    }
}

/** What each line on the equity chart is. */
@Composable
fun ChartKey(modifier: Modifier = Modifier, drawdown: Boolean = false) {
    Row(modifier, horizontalArrangement = Arrangement.spacedBy(14.dp), verticalAlignment = Alignment.CenterVertically) {
        if (drawdown) {
            KeyItem(Palette.Coral, "Strategy")
            KeyItem(Palette.Sky, "Buy and hold")
        } else {
            KeyItem(Palette.Brass, "Strategy")
            KeyItem(Palette.BrassPale, "Double costs", dashed = true)
            KeyItem(Palette.Sky, "Buy and hold")
        }
    }
}

@Composable
private fun KeyItem(color: Color, label: String, dashed: Boolean = false) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Canvas(Modifier.size(width = 16.dp, height = 8.dp)) {
            val effect = if (dashed) PathEffect.dashPathEffect(floatArrayOf(4.dp.toPx(), 3.dp.toPx())) else null
            drawLine(color, Offset(0f, size.height / 2), Offset(size.width, size.height / 2), 2.dp.toPx(), pathEffect = effect)
        }
        Spacer(Modifier.width(6.dp))
        Text(label, style = MaterialTheme.typography.labelMedium, color = Palette.Muted)
    }
}

private class Prepared(
    val series: List<List<Double>>,
    val lo: Double,
    val hi: Double,
    val ticks: List<Pair<Double, Double>>,
    val years: List<Pair<Int, String>>,
)

private fun linePath(values: List<Double>, x: (Int) -> Float, y: (Double) -> Float): Path = Path().apply {
    values.forEachIndexed { i, v -> if (i == 0) moveTo(x(i), y(v)) else lineTo(x(i), y(v)) }
}

private fun DrawScope.grid(lines: List<Pair<String, Float>>, measurer: androidx.compose.ui.text.TextMeasurer) {
    for ((label, yy) in lines) {
        drawLine(Palette.Rule, Offset(0f, yy), Offset(size.width, yy), 1f)
        val text = measurer.measure(label, AxisText)
        val ty = (yy - text.size.height - 2f).coerceAtLeast(0f)
        drawRect(Palette.Ink.copy(alpha = 0.7f), Offset(size.width - text.size.width - 4f, ty), Size(text.size.width + 4f, text.size.height.toFloat()))
        drawText(text, topLeft = Offset(size.width - text.size.width - 2f, ty))
    }
}

private fun DrawScope.years(
    marks: List<Pair<Int, String>>,
    x: (Int) -> Float,
    canvas: Size,
    measurer: androidx.compose.ui.text.TextMeasurer,
) {
    for ((i, year) in marks) {
        val xx = x(i)
        drawLine(Palette.Rule, Offset(xx, canvas.height - 16.dp.toPx()), Offset(xx, canvas.height - 12.dp.toPx()), 1f)
        val text = measurer.measure(year, AxisText)
        val tx = (xx - text.size.width / 2f).coerceIn(0f, canvas.width - text.size.width)
        drawText(text, topLeft = Offset(tx, canvas.height - text.size.height.toFloat()))
    }
}

private fun DrawScope.marker(xx: Float, top: Float, plotH: Float, dots: List<Pair<Float, Color>>) {
    drawLine(Palette.Muted.copy(alpha = 0.6f), Offset(xx, top), Offset(xx, top + plotH), 1.dp.toPx())
    for ((yy, color) in dots) {
        drawCircle(Palette.Ink, 5.dp.toPx(), Offset(xx, yy))
        drawCircle(color, 3.5.dp.toPx(), Offset(xx, yy))
    }
}
