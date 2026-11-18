"""Score the newest OUT-OF-SAMPLE gastank drop against realized actuals, and
append the result to a rolling history.

    python -m backend.run_accuracy_scoring            # auto-pick month + drop
    python -m backend.run_accuracy_scoring --target-month 2026-10
    python -m backend.run_accuracy_scoring --list     # what is scoreable, no run

WHY THIS EXISTS (2026-11-18)
----------------------------
`backend/score_forecast_accuracy.py` has been written and correct for a month
but sat OFF the chain, so in practice nothing was ever scored. The consequence
is the one that matters: with no accuracy record, no engine change can be shown
to be an improvement. Every tuning decision in this project -- the seasonal
floor, the loc allocator, the pipeline ramp, the 12% cap -- was argued from
reasoning and spot checks, not from a measured error that went down. This step
closes that, cheaply, by running after every refresh.

It is a THIN layer. It does not re-implement scoring; it chooses the inputs and
calls that module, then appends the network row to a rolling CSV so accuracy
accumulates build over build instead of living in one-off files.

WHAT "OUT OF SAMPLE" MEANS HERE, AND WHY THE DROP CHOICE IS LOAD-BEARING
-------------------------------------------------------------------------
A projection for month M may only be scored by a drop built BEFORE M started.
A drop built on 2026-10-20 has already seen two thirds of October in its `Now`
column, so scoring its "Oct 2026" figure measures bookkeeping, not forecasting,
and would flatter the engine badly. So this picks the NEWEST drop strictly
older than the first day of the target month -- the hardest honest test
available, since an older drop would forecast from further away.

WHICH MONTH
-----------
The most recent COMPLETE month that (a) the actuals sidecar covers to month end
and (b) has a qualifying drop. Actuals come from data/cache/user_breakdown.pkl,
which ACCUMULATES (the sidecar is key-merged, so it is not the 14-day window the
SQL pulls) -- on 2026-11-18 it holds 2026-08-20..2026-11-17, 88 snapshots. That
depth is what makes this possible at all; before the sidecar split there was no
retained history to score against.

BASELINES ARE NOT OPTIONAL. `persistence` and `drift` are always requested,
because a bias figure with nothing to beat is uninterpretable -- the scorer's own
docstring makes this point. If the engine cannot beat "assume nothing changes",
that is the finding.

NEVER FAILS THE CHAIN. Scoring is diagnostic. If no month is scoreable, or a
drop is missing, this reports why and exits 0, because a missing score is not a
reason to withhold a refreshed deliverable.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
HISTORY = DATA / "accuracy_history.csv"

VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
PYTHON = str(VENV_PY) if VENV_PY.exists() else sys.executable

_DROP = re.compile(r"gastank_v3_(\d{4}-\d{2}-\d{2})_momentum_normalized\.xlsx$")


def available_drops() -> list[tuple[pd.Timestamp, Path]]:
    out = []
    for p in DATA.glob("gastank_v3_*_momentum_normalized.xlsx"):
        if m := _DROP.search(p.name):
            out.append((pd.Timestamp(m.group(1)), p))
    return sorted(out)


def actuals_span() -> tuple[pd.Timestamp, pd.Timestamp] | None:
    pkl = DATA / "cache" / "user_breakdown.pkl"
    if not pkl.exists():
        return None
    ub = pd.read_pickle(pkl)
    col = next((c for c in ub.columns if "date" in c.lower() or "week" in c.lower()), None)
    if col is None:
        return None
    d = pd.to_datetime(ub[col], errors="coerce").dropna()
    return (d.min(), d.max()) if len(d) else None


def scoreable(verbose: bool = False) -> list[tuple[pd.Period, Path]]:
    """(month, drop) pairs where the drop predates the month and actuals cover it."""
    span = actuals_span()
    drops = available_drops()
    if span is None or not drops:
        return []
    first_act, last_act = span
    out = []
    # A month is complete in the actuals when we hold a snapshot at/after its end.
    m = pd.Period(first_act, freq="M")
    while m.to_timestamp(how="end") <= last_act:
        start = m.to_timestamp(how="start")
        prior = [(d, p) for d, p in drops if d < start]
        if prior:
            out.append((m, prior[-1][1]))          # NEWEST drop that still predates M
        elif verbose:
            print(f"  {m}: complete in actuals, but no drop predates {start.date()}")
        m += 1
    return out


def usable_baselines(drop: Path, drift_days: int = 60) -> list[str]:
    """Only ask for baselines the retained actuals can actually build.

    `persistence` needs one snapshot at the drop's build date. `drift` needs a
    SECOND one `drift_days` earlier to measure the drift from, and the scorer
    raises SystemExit when it is missing -- AFTER scoring everything else, which
    discards the whole run's CSV. Observed 2026-11-18: scoring Oct from the
    09-28 drop needed 2026-07-30 and the sidecar starts 2026-08-20, so a
    complete v3 + persistence result was thrown away over an unobtainable
    baseline. Asking only for what exists avoids that without touching the
    scorer's own semantics.
    """
    span = actuals_span()
    if span is None:
        return []
    first, _ = span
    m = _DROP.search(drop.name)
    as_of = pd.Timestamp(m.group(1)) if m else None
    kinds = ["persistence"]
    if as_of is not None and first <= as_of - pd.Timedelta(days=drift_days):
        kinds.append("drift")
    else:
        need = (as_of - pd.Timedelta(days=drift_days)).date() if as_of is not None else "?"
        print(f"  (skipping 'drift' baseline: needs an actuals snapshot at/before "
              f"{need}, earliest held is {first.date()})", flush=True)
    return kinds


def run(month: pd.Period, drop: Path, actuals_date: str | None) -> int:
    cmd = [PYTHON, "-m", "backend.score_forecast_accuracy",
           "--target-month", str(month),
           "--drop", f"v3={drop}",
           "--baseline", ",".join(usable_baselines(drop))]
    if actuals_date:
        cmd += ["--actuals-date", actuals_date]
    else:
        # Month end, so the projection (end-of-month state) is compared like for like.
        cmd += ["--actuals-date", str(month.to_timestamp(how="end").date())]
    print(f"  $ {' '.join(cmd[2:])}", flush=True)
    return subprocess.run(cmd, cwd=str(ROOT)).returncode


def newest_scored_csv(month: pd.Period) -> Path | None:
    c = sorted(DATA.glob(f"forecast_accuracy_scored_{month}_vs_*.csv"),
               key=lambda p: p.stat().st_mtime)
    return c[-1] if c else None


def append_history(month: pd.Period, drop: Path, csv: Path) -> pd.DataFrame | None:
    """Keep one row per (target_month, engine) at network level, newest wins."""
    df = pd.read_csv(csv)
    net = df[df["level"] == "network"].copy()
    if net.empty:
        return None
    net["target_month"] = str(month)
    net["drop_file"] = net.get("drop_file", pd.Series(drop.name, index=net.index))
    net["scored_at"] = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")
    net["drop_date"] = (m.group(1) if (m := _DROP.search(drop.name)) else "")
    keep = [c for c in ["scored_at", "target_month", "drop_date", "engine",
                        "projected_pe", "actual_pe", "bias_pct",
                        "median_site_abs_pct", "sites_within_5pct", "total_sites",
                        "actuals_date", "actuals_is_month_end",
                        "scoring_like_for_like", "drop_file"] if c in net.columns]
    net = net[keep]
    if HISTORY.exists():
        prev = pd.read_csv(HISTORY)
        both = pd.concat([prev, net], ignore_index=True)
        both = both.drop_duplicates(subset=["target_month", "engine"], keep="last")
    else:
        both = net
    both.to_csv(HISTORY, index=False)
    return net


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--target-month", default=None, help="e.g. 2026-10 (default: newest scoreable)")
    ap.add_argument("--actuals-date", default=None)
    ap.add_argument("--all", action="store_true", help="score every scoreable month")
    ap.add_argument("--list", action="store_true", help="show what is scoreable and exit")
    args = ap.parse_args()

    span = actuals_span()
    print(f"actuals span : {span[0].date()} .. {span[1].date()}" if span
          else "actuals span : NONE (data/cache/user_breakdown.pkl missing)")
    pairs = scoreable(verbose=args.list)
    if args.list:
        print(f"drops on disk : {len(available_drops())}")
        print("scoreable (month <- newest drop that predates it):")
        for m, p in pairs:
            print(f"  {m}  <-  {p.name}")
        if not pairs:
            print("  (none)")
        return 0

    if not pairs:
        print("! nothing scoreable yet — need a completed month whose actuals are "
              "held AND a drop built before that month started. Not an error.",
              flush=True)
        return 0

    if args.target_month:
        want = pd.Period(args.target_month, freq="M")
        pairs = [(m, p) for m, p in pairs if m == want]
        if not pairs:
            print(f"! {args.target_month} is not scoreable (see --list). Not an error.")
            return 0
    elif not args.all:
        pairs = pairs[-1:]                      # newest only

    rc_any = 0
    for m, drop in pairs:
        print(f"\n=== scoring {m} using {drop.name} "
              f"(built {_DROP.search(drop.name).group(1)}, before {m.to_timestamp().date()})",
              flush=True)
        rc = run(m, drop, args.actuals_date)
        if rc != 0:
            print(f"! scorer exited {rc} for {m} — continuing", flush=True)
            rc_any = rc
            continue
        csv = newest_scored_csv(m)
        if csv is None:
            print(f"! no scored csv found for {m}", flush=True)
            continue
        net = append_history(m, drop, csv)
        if net is not None:
            print(f"\n  --> appended {len(net)} network row(s) to {HISTORY.name}")
            cols = [c for c in ["engine", "projected_pe", "actual_pe", "bias_pct",
                                "median_site_abs_pct"] if c in net.columns]
            print(net[cols].to_string(index=False))

    if HISTORY.exists():
        h = pd.read_csv(HISTORY)
        print(f"\naccuracy history: {len(h)} row(s) across "
              f"{h['target_month'].nunique()} month(s) -> {HISTORY}")
    # Diagnostic step: never fail the chain on a scoring problem.
    if rc_any:
        print("(scorer reported a problem above; exiting 0 because scoring is "
              "diagnostic and must not block a refresh)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
