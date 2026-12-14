package com.jondude.trader.core

import kotlin.math.floor
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow

/** Chart maths kept out of the UI so it can be tested on a plain JVM. */
object Series {
    /** Fall from the running peak at each point: 0 at a new high, -0.2 at 20% down. */
    fun drawdown(equity: List<Double>, initial: Double? = null): List<Double> {
        var peak = initial ?: Double.NEGATIVE_INFINITY
        return equity.map { v ->
            peak = max(peak, v)
            if (peak > 0) v / peak - 1.0 else 0.0
        }
    }

    /** Growth of each value relative to the first: 1.0 at the start. */
    fun rebase(values: List<Double>): List<Double> {
        val first = values.firstOrNull() ?: return emptyList()
        return if (first == 0.0) values.map { 0.0 } else values.map { it / first }
    }

    /** Smallest and largest of several series, ignoring NaN. */
    fun range(vararg series: List<Double>): Pair<Double, Double> {
        var lo = Double.POSITIVE_INFINITY
        var hi = Double.NEGATIVE_INFINITY
        for (s in series) for (v in s) if (!v.isNaN()) {
            lo = min(lo, v)
            hi = max(hi, v)
        }
        if (lo > hi) return 0.0 to 1.0
        if (lo == hi) return (lo - 1.0) to (hi + 1.0)
        return lo to hi
    }

    /** Up to about [count] round axis values between [lo] and [hi] (1, 2 or 5 times a power of ten). */
    fun niceTicks(lo: Double, hi: Double, count: Int = 4): List<Double> {
        if (!(hi > lo) || count < 1) return listOf(lo)
        val raw = (hi - lo) / count
        val mag = 10.0.pow(floor(log10(raw)))
        val step = listOf(1.0, 2.0, 2.5, 5.0, 10.0).map { it * mag }.first { it >= raw }
        val first = kotlin.math.ceil(lo / step) * step
        val out = mutableListOf<Double>()
        var v = first
        while (v <= hi + step * 1e-9) {
            out += if (kotlin.math.abs(v) < step * 1e-9) 0.0 else v
            v += step
        }
        return out
    }

    /**
     * Round values for a log-scale axis between [lo] and [hi] (both above zero):
     * 1, 2 and 5 times powers of ten, thinned to about [count] marks.
     */
    fun logTicks(lo: Double, hi: Double, count: Int = 5): List<Double> {
        if (!(lo > 0) || !(hi > lo)) return listOf(lo)
        val out = mutableListOf<Double>()
        var mag = 10.0.pow(floor(log10(lo)))
        while (mag <= hi) {
            for (m in listOf(1.0, 2.0, 5.0)) {
                val v = m * mag
                if (v >= lo && v <= hi) out += v
            }
            mag *= 10.0
        }
        if (out.size <= count) return if (out.isEmpty()) listOf(lo, hi) else out
        val powers = out.filter { log10(it).let { l -> kotlin.math.abs(l - kotlin.math.round(l)) < 1e-9 } }
        if (powers.size >= 2) {
            val stride = kotlin.math.ceil(powers.size / count.toDouble()).toInt()
            return powers.filterIndexed { i, _ -> i % stride == 0 }
        }
        val stride = kotlin.math.ceil(out.size / count.toDouble()).toInt()
        return out.filterIndexed { i, _ -> i % stride == 0 }
    }

    /** Index of the point nearest a fraction [x] (0..1) of the way along [size] points. */
    fun indexAt(x: Float, size: Int): Int {
        if (size <= 1) return 0
        return (x.coerceIn(0f, 1f) * (size - 1)).let { kotlin.math.round(it).toInt() }
    }

    /** Year boundaries worth labelling on a time axis, as (index, year) pairs. */
    fun yearMarks(dates: List<String>, maxMarks: Int = 5): List<Pair<Int, String>> {
        if (dates.isEmpty()) return emptyList()
        val firsts = mutableListOf<Pair<Int, String>>()
        var lastYear = ""
        dates.forEachIndexed { i, d ->
            val y = d.take(4)
            if (y != lastYear) {
                if (i > 0) firsts += i to y
                lastYear = y
            }
        }
        if (firsts.size <= maxMarks) return firsts
        val stride = kotlin.math.ceil(firsts.size / maxMarks.toDouble()).toInt()
        return firsts.filterIndexed { i, _ -> i % stride == 0 }
    }
}
