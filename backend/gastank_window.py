"""Single source of truth for the gastank chain's forward month window.

WHY THIS EXISTS (2026-08-03): the canonical build (`build_gastank_v2.py`) pins
its horizon with `GASTANK_TODAY=YYYY-MM-DD` so the whole chain holds a fixed
forward window across a calendar roll. But every post-processor used to
HARDCODE that window as `["Now", "Jul 2026", ... "Feb 2027"]`. Once the real
calendar advanced past the pin, the two silently disagreed: the 2026-07-29
build still emitted a `Jul 2026` column that had already ended, `Mar 2027`
never made it into the exports, and the Replit twin had to drop the dead
column and pad a flat `Mar 27` of its own. Bumping the pin without touching
the literals is worse — the pivots reindex on labels, so a mismatched list
yields all-zero columns and a silently truncated export (the exact failure the
refresh-chain memo warns about).

So the window is derived ONCE, here, from the same env var the build reads:

    anchor  = GASTANK_TODAY (or real today if unset)
    forward = the FORWARD_MONTHS calendar months AFTER the anchor's month
    labels  = ["Now"] + [f"%b %Y" for each forward month]

Anchor semantics match `build_gastank_v2`: the horizon starts the month AFTER
the anchor month, so pin mid-previous-month to make the first forward column
the current month (anchor 2026-07-15 -> first forward "Aug 2026"). Keeping the
pin one month behind real today is the convention — it means `Now` is the live
census and every forward column is genuinely in the future.

Consumers: add_pe_to_amos_overlay, build_momentum_overlay,
build_growth_split_dashboard, gastank_amos_all_sites_overlay,
trim_overlay_window. Import `month_labels()` instead of writing a literal.
"""
import os
from datetime import date

import pandas as pd

# Export window length. The canonical build's own HORIZON_MONTHS is 12 (for the
# Network Planner); the exports/OL2 comparison window is the shorter 8. The
# trim step is what reconciles the two — see trim_overlay_window.py.
FORWARD_MONTHS = 8
NOW_LABEL = "Now"
_LABEL_FMT = "%b %Y"


def anchor_month(anchor: str | None = None) -> pd.Period:
    """Month Period of the horizon anchor. Honours GASTANK_TODAY like the build."""
    raw = anchor or os.environ.get("GASTANK_TODAY")
    if raw:
        y, m, d = (int(x) for x in str(raw).split("-"))
        return pd.Period(year=y, month=m, freq="M")
    t = date.today()
    return pd.Period(year=t.year, month=t.month, freq="M")


def forward_periods(n: int = FORWARD_MONTHS, anchor: str | None = None) -> list[pd.Period]:
    """The n calendar months strictly AFTER the anchor month, in order."""
    a = anchor_month(anchor)
    return [a + i for i in range(1, n + 1)]


def month_labels(n: int = FORWARD_MONTHS, anchor: str | None = None) -> list[str]:
    """['Now', 'Aug 2026', ...] — the canonical export column order."""
    return [NOW_LABEL] + [p.strftime(_LABEL_FMT) for p in forward_periods(n, anchor)]


def forward_labels(n: int = FORWARD_MONTHS, anchor: str | None = None) -> list[str]:
    """month_labels() without 'Now'."""
    return [p.strftime(_LABEL_FMT) for p in forward_periods(n, anchor)]


def describe(n: int = FORWARD_MONTHS, anchor: str | None = None) -> str:
    """One-line provenance string worth printing at the top of every chain step."""
    lab = forward_labels(n, anchor)
    src = "GASTANK_TODAY" if (anchor or os.environ.get("GASTANK_TODAY")) else "today"
    return (f"[window] anchor={anchor_month(anchor)} (from {src}) -> "
            f"{NOW_LABEL} + {len(lab)} months {lab[0]}..{lab[-1]}")


if __name__ == "__main__":
    print(describe())
    print(month_labels())
