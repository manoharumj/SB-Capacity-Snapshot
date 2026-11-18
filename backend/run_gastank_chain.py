"""
Driver for the gastank full-refresh chain.

    python -m backend.run_gastank_chain                      # GlidePath only (default)
    python -m backend.run_gastank_chain --profile full       # + the dashboard outputs
    python -m backend.run_gastank_chain --resume-from momentum
    python -m backend.run_gastank_chain --list
    python -m backend.run_gastank_chain --dry-run

WHY THIS EXISTS (2026-11-16)
----------------------------
Until now the chain existed only as a prose checklist in
.claude/hooks/full_refresh_reminder.py, executed by hand one `python -m` at a
time. That cost real money three ways:

  * NO RESUMABILITY. A failure at step 7 meant re-running from memory, usually
    from the top.
  * GASTANK_TODAY HAD TO BE EXPORTED FOR EVERY STEP. backend/gastank_window.py
    derives each consumer's month list from it, so one forgotten export silently
    produces a truncated or misaligned window. trim_overlay_window.py exists
    specifically because of a prior failure of exactly this kind.
  * EACH STEP RECOMPUTED ITS OWN date.today(). A run straddling midnight split
    its filenames across two dates and the later steps could not find the
    earlier ones' output.

This driver fixes all three: one pinned anchor and one pinned build date,
exported to every subprocess; per-step completion markers so --resume-from is
cheap; and a timing table at the end (same shape as the one
_refresh_gastank_inputs already prints).

PROFILES
--------
`glidepath` (default) builds only what the GlidePath workbook actually needs.
`full` additionally builds the local dashboard's artifacts.

The split is NOT a guess -- it comes from tracing which files each step reads:

    step1 --+-- canonical --> normalized --> [dashboard only]
            |
            +-- amos -> trim -> add_pe -> normalize --+-- momentum -> glidepath
                                                      |
                                                      +-- growth_split (HTML, no
                                                          code reader at all)

gastank_amos_all_sites_overlay does NOT read gastank_v3.xlsx -- it monkey-patches
the outbound loader and RE-RUNS the engine, writing its own workbook, and that is
what the rest of the chain consumes. So on the glidepath profile the canonical
build is skipped entirely and the engine runs ONCE instead of twice. Nothing the
canonical produces is reachable from the GlidePath file; readers of
gastank_v3.xlsx are build_normalized_canonical, gastank_pivot, planning_v2 and
site_occupancy -- every one of them dashboard code.

DO NOT delete the skipped modules. build_momentum_overlay imports PE_FACTOR from
build_normalized_canonical, so that module must stay importable even when its
step does not run. The dashboard comes back with `--profile full`, no code change.

ANCHOR SEMANTICS (the part that is easy to get wrong)
-----------------------------------------------------
GASTANK_TODAY is pinned to the 15th of the PREVIOUS month, because
gastank_window starts its window the month AFTER the anchor month. Pinning the
15th of last month makes the first forward column the CURRENT month. Pinning
today's date would skip a month. --anchor overrides it if you need a specific
window; --build-date overrides the output filename date.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
STATE_DIR = DATA / ".chain_state"

# Prefer the project venv; a bare `python` on this machine lacks pydantic_settings.
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
PYTHON = str(VENV_PY) if VENV_PY.exists() else sys.executable


# --------------------------------------------------------------------------
# Step table. This is the single source of truth for the chain's shape --
# the reminder hook should read it rather than keeping its own copy.
# --------------------------------------------------------------------------
# name:     short id used by --resume-from and the state markers
# module:   python -m target
# profiles: which profiles run this step
# note:     one line shown in --list / --dry-run
STEPS: list[dict] = [
    dict(name="inputs", module="backend._refresh_gastank_inputs",
         profiles={"glidepath", "full"},
         note="Refresh the six Synapse/Analytics inputs (3-way parallel)"),
    dict(name="canonical", module="backend.build_gastank_v2",
         profiles={"full"}, pre="move_canonical_aside",
         note="Canonical engine run -> gastank_v3.xlsx (DASHBOARD ONLY)"),
    dict(name="normalized", module="backend.build_normalized_canonical",
         profiles={"full"},
         note="-> gastank_v3_normalized.xlsx (DASHBOARD ONLY)"),
    dict(name="amos", module="backend.gastank_amos_all_sites_overlay",
         profiles={"glidepath", "full"},
         note="AMOS outbound overlay; re-runs the engine -> _amos_all_sites.xlsx"),
    # trim + add_pe + normalize, merged into ONE pass over the workbook
    # (2026-11-16). Separately they were 1m45 + 2m01 + 2m52 = 6m38s, of which
    # ~90-100% was serialisation: each read the whole ~14 MB workbook, changed
    # one or two sheets, and wrote it all back so the next could read it again.
    # Merged: 96s, of which 8.9s is compute and 87s is the single read+write.
    # Verified bit-identical across all 9 sheets (2.9M cells, zero differences).
    # The three modules still run standalone and share the same functions --
    # see backend/build_export_pipeline.py. Use --only trim add_pe normalize to
    # run them the old way (writes the intermediates, costs back the time).
    dict(name="pipeline", module="backend.build_export_pipeline",
         profiles={"glidepath", "full"},
         note="trim + add_pe + normalize in one pass -> _fully_normalized.xlsx"),
    dict(name="trim", module="backend.trim_overlay_window",
         profiles=set(),
         note="[legacy, off by default] trim only; folded into 'pipeline'"),
    dict(name="add_pe", module="backend.add_pe_to_amos_overlay",
         profiles=set(),
         note="[legacy, off by default] add_pe only; folded into 'pipeline'"),
    dict(name="normalize", module="backend.normalize_over_projected",
         profiles=set(),
         note="[legacy, off by default] normalize only; folded into 'pipeline'"),
    dict(name="momentum", module="backend.build_momentum_overlay",
         profiles={"glidepath", "full"},
         note="-> _momentum_normalized.xlsx (+ site_reach_month, live capacity)"),
    dict(name="growth_split", module="backend.build_growth_split_dashboard",
         profiles={"full"},
         note="-> growth_split_dashboard_<date>.html (STANDALONE, no code reader)"),
    dict(name="glidepath", module="backend.build_glidepath_export",
         profiles={"glidepath", "full"},
         note="-> 'Gastank GlidePath <MM.DD.YYYY> Floored Reach V3 build.xlsx'"),
    # Diagnostic, runs LAST and never blocks the deliverable (the module exits 0
    # even when it cannot score). Scores the newest drop that predates a
    # completed month against realized actuals, and appends to
    # data/accuracy_history.csv so error is tracked build over build. Wired up
    # 2026-11-18 -- score_forecast_accuracy had been correct and OFF the chain
    # for a month, which meant no engine change in this project had ever been
    # shown to reduce a measured error. First run: Oct 2026 from the 09-28 drop
    # came in at +14.05% bias / 16.3% median site error against a persistence
    # baseline's -5.15% / 6.8%.
    dict(name="score", module="backend.run_accuracy_scoring",
         profiles={"glidepath", "full"},
         note="score the newest out-of-sample drop -> data/accuracy_history.csv"),
]

STEP_NAMES = [s["name"] for s in STEPS]


def default_anchor(today: date | None = None) -> str:
    """The 15th of the PREVIOUS month -- see ANCHOR SEMANTICS in the docstring."""
    t = today or date.today()
    y, m = (t.year - 1, 12) if t.month == 1 else (t.year, t.month - 1)
    return f"{y:04d}-{m:02d}-15"


def move_canonical_aside(env: dict, dry: bool) -> None:
    """
    build_gastank_v2 appends when gastank_v3.xlsx exists, which both slows the
    write and risks carrying a stale sheet forward. The checklist has always said
    to move it aside so the writer takes mode='w'; do it here so nobody forgets.
    """
    src = DATA / "gastank_v3.xlsx"
    if not src.exists():
        return
    dst = DATA / f"gastank_v3_prev_{time.strftime('%Y%m%d_%H%M')}.xlsx"
    print(f"    [pre] moving {src.name} -> {dst.name} (so the writer uses mode='w')")
    if not dry:
        shutil.move(str(src), str(dst))


PRE_HOOKS = {"move_canonical_aside": move_canonical_aside}


def marker(build_date: str, name: str) -> Path:
    return STATE_DIR / f"{build_date}__{name}.done"


def run_step(step: dict, env: dict, dry: bool) -> float:
    label = step["name"]
    print(f"\n=== {label}  ({step['module']})")
    print(f"    {step['note']}")
    if pre := step.get("pre"):
        PRE_HOOKS[pre](env, dry)
    if dry:
        print(f"    [dry-run] {PYTHON} -m {step['module']}")
        return 0.0
    t0 = time.perf_counter()
    proc = subprocess.run([PYTHON, "-m", step["module"]], cwd=str(ROOT), env=env)
    dt = time.perf_counter() - t0
    if proc.returncode != 0:
        raise RuntimeError(f"step '{label}' exited {proc.returncode} after {dt:.1f}s")
    print(f"    ok ({dt:.1f}s)")
    return dt


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Run the gastank refresh chain with a pinned window and date.")
    ap.add_argument("--profile", choices=("glidepath", "full"), default="glidepath",
                    help="glidepath (default) = only what the GlidePath export needs; "
                         "full = also build the local dashboard's artifacts")
    ap.add_argument("--anchor", default=None,
                    help="GASTANK_TODAY pin (default: the 15th of last month)")
    ap.add_argument("--build-date", default=None,
                    help="Date used in output filenames (default: today). Pinned once "
                         "so a run straddling midnight cannot split its filenames.")
    ap.add_argument("--resume-from", choices=STEP_NAMES, default=None,
                    help="Start at this step, skipping everything before it")
    ap.add_argument("--only", nargs="+", choices=STEP_NAMES, default=None,
                    help="Run only these steps")
    ap.add_argument("--skip", nargs="+", choices=STEP_NAMES, default=[],
                    help="Skip these steps")
    ap.add_argument("--reuse-completed", action="store_true",
                    help="Skip steps already marked done for this build date")
    ap.add_argument("--dry-run", action="store_true", help="Print the plan, run nothing")
    ap.add_argument("--list", action="store_true", help="Show the step table and exit")
    args = ap.parse_args()

    if args.list:
        print(f"{'step':<14}{'glidepath':<11}{'full':<6}note")
        for s in STEPS:
            g = "yes" if "glidepath" in s["profiles"] else "-"
            f = "yes" if "full" in s["profiles"] else "-"
            print(f"{s['name']:<14}{g:<11}{f:<6}{s['note']}")
        return 0

    anchor = args.anchor or default_anchor()
    build_date = args.build_date or date.today().isoformat()

    # Select steps.
    sel = [s for s in STEPS if args.profile in s["profiles"]]
    if args.only:
        sel = [s for s in STEPS if s["name"] in set(args.only)]
    if args.resume_from:
        start = STEP_NAMES.index(args.resume_from)
        sel = [s for s in sel if STEP_NAMES.index(s["name"]) >= start]
    if args.skip:
        sel = [s for s in sel if s["name"] not in set(args.skip)]
    if args.reuse_completed:
        sel = [s for s in sel if not marker(build_date, s["name"]).exists()]

    # ONE environment for every subprocess -- this is the whole point of the driver.
    env = dict(os.environ)
    env["GASTANK_TODAY"] = anchor
    env["GASTANK_BUILD_DATE"] = build_date   # advisory; steps that honour it will
    env["PYTHONUNBUFFERED"] = "1"

    print("=" * 72)
    print(f"gastank chain   profile={args.profile}")
    print(f"  GASTANK_TODAY = {anchor}   (15th of last month -> first forward "
          f"column is the current month)")
    print(f"  build date    = {build_date}")
    print(f"  python        = {PYTHON}")
    print(f"  steps         = {', '.join(s['name'] for s in sel) or '(none)'}")
    if args.profile == "glidepath":
        dash = [s["name"] for s in STEPS
                if "glidepath" not in s["profiles"] and "full" in s["profiles"]]
        legacy = [s["name"] for s in STEPS if not s["profiles"]]
        if dash:
            print(f"  dashboard     = {', '.join(dash)}  (skipped; "
                  f"use --profile full to build them)")
        if legacy:
            print(f"  legacy        = {', '.join(legacy)}  (folded into "
                  f"'pipeline'; --only runs them the old way)")
    print("=" * 72)

    if not sel:
        print("Nothing to do.")
        return 0

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    timings: list[tuple[str, float]] = []
    t_all = time.perf_counter()

    for step in sel:
        try:
            dt = run_step(step, env, args.dry_run)
        except RuntimeError as e:
            print(f"\n!! {e}")
            print(f"!! Fix it, then resume with:\n"
                  f"   python -m backend.run_gastank_chain --profile {args.profile} "
                  f"--anchor {anchor} --build-date {build_date} "
                  f"--resume-from {step['name']}")
            return 1
        timings.append((step["name"], dt))
        if not args.dry_run:
            marker(build_date, step["name"]).write_text(
                json.dumps({"seconds": dt, "at": time.strftime("%Y-%m-%d %H:%M:%S")}),
                encoding="utf-8")

    wall = time.perf_counter() - t_all
    if not args.dry_run:
        print("\n" + "=" * 72)
        print(f"=== TIMING (wall {wall:.1f}s = {wall/60:.1f} min) ===")
        for name, dt in sorted(timings, key=lambda x: -x[1]):
            print(f"  {dt:8.1f}s  {name}")
        print("=" * 72)
        gp = sorted(DATA.glob("Gastank GlidePath *.xlsx"),
                    key=lambda p: p.stat().st_mtime)
        if gp:
            newest = gp[-1]
            print(f"GlidePath: {newest.name}  "
                  f"({newest.stat().st_size/1e6:.1f} MB, "
                  f"{time.strftime('%H:%M', time.localtime(newest.stat().st_mtime))})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
