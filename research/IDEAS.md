# Ideas log

Write the hypothesis **before** you test it: why should this edge exist, and who is on the
other side of the trade? A rule with no story behind it is usually noise.

Every run is also recorded automatically in `log.jsonl` (strategy, settings, period, costs,
results, git commit). That file is what the Deflated Sharpe Ratio counts, so commit it and
don't delete lines from it, even for ideas that failed.

## Template

### YYYY-MM-DD: short name
- **Hypothesis:** why it should work, and who loses money to it
- **Rule:** exact entry, exit and sizing
- **Expected:** what "working" looks like (e.g. similar return, half the drawdown)
- **Result:** filled in after the run, at 1x and 2x costs, on the research period only
- **Decision:** keep, change (counts as a new variant) or drop

---

### 2026-12-14: SMA trend on broad ETFs (example)
- **Hypothesis:** investors under-react and then pile in late, so prices trend; stepping aside
  below the 200-day average avoids most of long bear markets. Those on the other side are
  investors who hold through drawdowns and pay for that with deeper losses.
- **Rule:** hold each ticker while its close is above its 200-day average, equal weight,
  otherwise cash. Decide at the close, trade at the next open.
- **Expected:** lower return than buy-and-hold in bull markets, noticeably smaller drawdowns.
- **Result:** _not run on real data yet_
- **Decision:** _pending_
