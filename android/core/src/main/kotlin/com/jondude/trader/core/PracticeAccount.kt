package com.jondude.trader.core

/**
 * Where a broker's practice (paper) account will plug in, in a later stage.
 *
 * Nothing implements this yet, on purpose. The plan only moves past backtests
 * once a strategy beats buy-and-hold out of sample at double costs (stage 1),
 * and even then the next step is paper trading with play money. So the
 * contract is shaped for that and nothing more:
 *
 * - [mode] can only be [Mode.PAPER]. There is no live mode to switch to; real
 *   orders would need a new type, a new review and a deliberate decision.
 * - The app never moves money. Funding any real account happens in the
 *   broker's own app, by the account owner.
 * - Orders come from the same strategy code the backtester runs, decided at a
 *   close and placed for the next open, so paper results can be compared
 *   line by line with the backtest.
 */
interface PracticeAccount {
    enum class Mode { PAPER }

    val mode: Mode
    val brokerName: String

    /** Cash, positions and equity as the broker reports them. */
    suspend fun snapshot(): PracticeSnapshot

    /** Target weights per ticker; the broker adapter turns them into paper orders. */
    suspend fun rebalance(targets: Map<String, Double>, note: String): List<PracticeOrder>
}

data class PracticeSnapshot(
    val asOf: String,
    val cash: Double,
    val equity: Double,
    val positions: Map<String, Double>,
)

data class PracticeOrder(
    val ticker: String,
    val side: String,
    val quantity: Double,
    val status: String,
)
