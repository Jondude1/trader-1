"""Strategy profiles for the paper account (Playbook v4 — the experiment lab).

Playbook v2/v3 hard-coded one set of trading parameters: a 14-day noise
band, RVOL ≥ 1, the top 3 by relative strength, 1% risk per trade, a +2R
profit target, a 90-minute time stop, entries from 10:00 ET. Playbook v4
names that set the **champion** profile and runs four **challenger**
profiles against it in parallel shadow books, each changing exactly one
idea, so the nightly scorecard can show which knobs — if any — actually
earn their keep:

- ``tight``  — only the single strongest name, and only on real volume
  (RVOL ≥ 1.5, top-1 RS). Hypothesis: fewer, better entries.
- ``loose``  — a shorter 7-day band, RVOL ≥ 0.8, top-5 RS. Hypothesis:
  the champion's gates are too strict and miss good moves.
- ``runner`` — no fixed profit target; once a trade reaches +1R its stop
  ratchets to breakeven, and at +2R to +1R, letting winners run.
  Hypothesis: the +2R cap cuts the best trades short.
- ``fast``   — entries from 09:45 and a 60-minute time stop. Hypothesis:
  the first half hour and slow trades are where the money is.

The live account and the signals-only shadow run the champion, exactly
as in v3 — a challenger can only be promoted by Jon, by hand, after the
20-day eligibility window (see :meth:`trader.paper.PaperAccount.scorecard`).
Nothing here ever changes the live rules on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time


@dataclass(frozen=True)
class Profile:
    """One parameter set for the entry gates, sizing and code exits.

    The defaults *are* the champion: Playbook v2/v3's numbers, unchanged.
    A challenger overrides only the fields its hypothesis is about.
    """

    name: str
    #: Noise-band lookback, in trading days (the band cache carries 7 and 14).
    band_days: int = 14
    #: Minimum relative volume for a candidate to qualify.
    rvol_min: float = 1.0
    #: How many of the universe's RS leaders may qualify.
    rs_top_n: int = 3
    #: Risk budget per trade, as a fraction of total account value
    #: (halved while the drawdown from the peak is 10% or worse).
    risk_pct: float = 0.01
    #: Profit target in multiples of the per-share risk (unused when trailing).
    target_r: float = 2.0
    #: A trade that has not reached +1R within this many minutes is closed.
    time_stop_min: int = 90
    #: Entries open no earlier than this Eastern time.
    entry_start: time = time(10, 0)
    #: Trail the stop (+1R → breakeven, +2R → +1R) instead of a fixed target.
    trailing: bool = False


#: The live playbook: the real account and the signals-only shadow.
CHAMPION = Profile(name="champion")

#: Fewer, better entries: real volume only, the single strongest name.
TIGHT = Profile(name="tight", rvol_min=1.5, rs_top_n=1)

#: Wider gates: a 7-day band, a lower volume bar, five names deep.
LOOSE = Profile(name="loose", band_days=7, rvol_min=0.8, rs_top_n=5)

#: Let winners run: a ratcheting stop instead of the fixed +2R target.
RUNNER = Profile(name="runner", trailing=True)

#: Earlier entries, quicker verdicts: 09:45 entries, a 60-minute time stop.
FAST = Profile(name="fast", time_stop_min=60, entry_start=time(9, 45))

#: The challenger profiles, in scorecard order.
CHALLENGERS: dict[str, Profile] = {
    profile.name: profile for profile in (TIGHT, LOOSE, RUNNER, FAST)
}


def variant_section(name: str) -> str:
    """The state-file section a challenger book lives under."""
    return f"lab_{name}"
