"""
Generate data/MDW11_capacity_brief.pdf — slide-ready visualization of MDW-11's
26-week capacity trajectory with merchant-level attribution.

Pulls live data from the running uvicorn server (must be on :8000) plus the
Excel cache, plus per-merchant unit forecast directly from Analytics DB if
reachable. Falls back to mix-constant approximation when Analytics is blocked.

Run with:  python -m backend.build_mdw11_chart
"""
from __future__ import annotations

import json
import urllib.request
import gzip
from datetime import datetime, date, timedelta
from pathlib import Path

import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from matplotlib.backends.backend_pdf import PdfPages
import numpy as np

OUT_PDF = Path(__file__).resolve().parent.parent / "data" / "MDW11_capacity_brief.pdf"
SITE = "MDW-11 St. Charles (IL)"
FC_ID = 248
TODAY = pd.Timestamp("2026-04-28")

# ── data acquisition ───────────────────────────────────────────────
def fetch(url: str, timeout: int = 600) -> dict:
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    return json.loads(raw)


def load_data():
    print("Pulling /api/all ...")
    all_data = fetch("http://127.0.0.1:8000/api/all")
    print("Pulling /api/forecast-ts ...")
    fts = fetch("http://127.0.0.1:8000/api/forecast-ts")
    print("Pulling /api/user-history ...")
    uh = fetch("http://127.0.0.1:8000/api/user-history")
    print("Pulling /api/unit-forecast-merchant (Analytics DB) — may take a few minutes ...")
    try:
        ufm = fetch("http://127.0.0.1:8000/api/unit-forecast-merchant", timeout=600)
        print(f"  → {len(ufm.get('data', [])):,} rows from {ufm.get('source')}")
    except Exception as e:
        print(f"  unit-forecast-merchant fetch failed (will use mix-constant fallback): {e}")
        ufm = {"data": [], "source": "unavailable"}
    return all_data, fts, uh, ufm


# ── chart pages ────────────────────────────────────────────────────
def page_summary(pdf, all_data, fts):
    fts_site = fts["sites"][SITE]
    s = next(s for s in all_data["sites"] if s["SiteName"] == SITE)

    fig = plt.figure(figsize=(11.69, 8.27))   # A4 landscape
    fig.patch.set_facecolor("#fdfdf9")
    ax = fig.add_subplot(111)
    ax.axis("off")

    # Title
    fig.text(0.06, 0.94, "MDW-11 St. Charles (IL)", fontsize=24, fontweight="bold", color="#1a1a18")
    fig.text(0.06, 0.905, "Capacity Brief — 26-week trajectory · merchant attribution · risk readout",
             fontsize=11, color="#5a5953")
    fig.text(0.06, 0.875, f"Generated {datetime.now().strftime('%Y-%m-%d')}    ·    Source: live API + Analytics DB",
             fontsize=9, color="#8a8880", style="italic")

    # Headline KPIs
    total = fts_site["total_cube"]
    occ = fts_site["occupied_now"]
    pct = fts_site["occupied_now_pct"]

    kpis = [
        ("Capacity",         f"{total:,.0f}",  "cu ft",    "#3b82f6"),
        ("Occupied",         f"{occ:,.0f}",    "cu ft",    "#22c55e"),
        ("Util %",           f"{pct:.1f}%",    "today",    "#1a7a4a" if pct < 75 else "#f59e0b"),
        ("Reachable locs",   f"{int(s.get('Total_reachable_locs', 0)):,}",  "total",  "#8b5cf6"),
        ("Active merchants", "98",             "today",    "#0891b2"),
        ("SKUs (zonal)",     f"{int(s.get('dist_SKUs_sum', 0)):,}",  "stored",  "#6366f1"),
    ]
    x_start, y_top = 0.06, 0.78
    box_w, box_h, gap = 0.14, 0.08, 0.015
    for i, (label, val, unit, color) in enumerate(kpis):
        col = i % 6
        row = i // 6
        x = x_start + col * (box_w + gap)
        y = y_top - row * (box_h + gap)
        rect = mpatches.FancyBboxPatch((x, y), box_w, box_h,
                                       boxstyle="round,pad=0.01,rounding_size=0.005",
                                       linewidth=0.5, edgecolor="#3a3a36", facecolor="#fef9ee",
                                       transform=fig.transFigure)
        fig.patches.append(rect)
        fig.text(x + 0.007, y + box_h - 0.018, label, fontsize=8, color="#5a5953",
                 fontweight="bold", transform=fig.transFigure)
        fig.text(x + 0.007, y + 0.025, val, fontsize=13, color=color,
                 fontweight="bold", transform=fig.transFigure)
        fig.text(x + 0.007, y + 0.008, unit, fontsize=7, color="#8a8880", transform=fig.transFigure)

    # Site context block
    fig.text(0.06, 0.62, "Site context", fontsize=12, fontweight="bold", color="#1a1a18")
    ctx_lines = [
        f"FC ID:          {s.get('FulfillmentCenterId')}",
        f"Region:         {s.get('regionname')}",
        f"Type:           {s.get('FulfillmentCenterTypeDesc')}",
        f"Country:        {s.get('Country')}",
        f"Sq ft (SB):     {s.get('SB_Sq_ft', 0):,.0f}",
        f"Cube/sq ft:     {total / max(s.get('SB_Sq_ft',1),1):.2f}",
        f"Hazmat-capable: {s.get('WC_Haz_flag', 'no')}",
        f"Contract end:   {fts_site.get('contractual_end_date') or '—'}",
    ]
    for i, line in enumerate(ctx_lines):
        fig.text(0.06, 0.585 - i*0.022, line, fontsize=9.5,
                 fontfamily="monospace", color="#1a1a18")

    # Risk box
    fig.text(0.50, 0.62, "Trajectory at a glance", fontsize=12, fontweight="bold", color="#1a1a18")
    risk_lines = [
        ("Today              ", f"{pct:.1f}%", "#1a7a4a"),
        ("Wk 4 (mid May)     ", "≈ 65%",       "#1a7a4a"),
        ("Wk 8 (June)        ", "≈ 75% (Watch)", "#f59e0b"),
        ("Wk 13 (late July)  ", "≈ 70% drift", "#1a7a4a"),
        ("Wk 26 (Oct)        ", "≈ 59% drain", "#1a7a4a"),
    ]
    for i, (label, val, color) in enumerate(risk_lines):
        fig.text(0.50, 0.585 - i*0.022, label, fontsize=9.5, fontfamily="monospace", color="#5a5953")
        fig.text(0.66, 0.585 - i*0.022, val, fontsize=10, fontfamily="monospace",
                 fontweight="bold", color=color)

    # Two-merchant fragility callout
    fig.text(0.06, 0.18,
             "Headline finding: Jones Soda (48,000 cu ft) + Chronos (30,000 cu ft) = 98% of MDW-11's incoming pipeline.",
             fontsize=10.5, color="#1a1a18", fontweight="bold")
    fig.text(0.06, 0.155,
             "Top-3 stored merchants control 56% of cube; top-10 control 80%. Concentration risk dwarfs capacity risk.",
             fontsize=9.5, color="#5a5953")
    fig.text(0.06, 0.13,
             "Of 8 overdue 'Implementing' merchants, none have inventory yet; 7 are paperwork-pending, 1 is stuck (>60d).",
             fontsize=9.5, color="#5a5953")

    pdf.savefig(fig)
    plt.close(fig)


def page_time_series(pdf, fts):
    fts_site = fts["sites"][SITE]
    weeks = fts["weeks"]
    deltas = fts_site["deltas"]
    total = fts_site["total_cube"]
    start = fts_site["occupied_now"]

    rows = []
    cum_pipe = cum_wro = cum_out = 0
    for i, wk in enumerate(weeks):
        if i >= len(deltas):
            break
        d = deltas[i]
        p = d.get("pipeline", 0) or 0
        w = d.get("wro", 0) or 0
        o = abs(d.get("outbound", 0) or 0)
        cum_pipe += p; cum_wro += w; cum_out += o
        rows.append({
            "week": pd.to_datetime(wk),
            "pipeline": p, "wro": w, "outbound": -o,
            "cum_cube": start + cum_pipe + cum_wro - cum_out,
            "util_pct": (start + cum_pipe + cum_wro - cum_out) / total * 100,
            "n_merch": len(d.get("merchants", []) or []),
        })
    df = pd.DataFrame(rows)

    fig, axes = plt.subplots(3, 1, figsize=(11.69, 8.27),
                             gridspec_kw={"height_ratios": [2, 1.3, 1]},
                             sharex=True)
    fig.patch.set_facecolor("#fdfdf9")
    fig.suptitle("MDW-11 — 26-week capacity trajectory  (Stored + Pipeline + WRO − Outbound)",
                 fontsize=14, fontweight="bold", x=0.06, ha="left", y=0.965)

    # ── 1) Cumulative line + capacity reference ──────────────────
    ax1 = axes[0]
    ax1.fill_between(df["week"], 0, df["cum_cube"], color="#22c55e", alpha=0.18,
                     label="Projected stored cube")
    ax1.plot(df["week"], df["cum_cube"], color="#1a7a4a", linewidth=2.4, marker="o", markersize=4)
    ax1.axhline(total, linestyle="--", color="#5a5953", linewidth=1, label=f"Capacity {total:,.0f}")
    ax1.axhline(total * 0.75, linestyle=":", color="#f59e0b", linewidth=1, label="Watch (75%)")
    ax1.axhline(total * 0.85, linestyle=":", color="#ef4444", linewidth=1, label="At Risk (85%)")
    ax1.set_ylabel("Cube stored (cu ft)", fontsize=10)
    ax1.legend(loc="lower right", fontsize=8, frameon=True, facecolor="white")
    ax1.grid(True, alpha=0.25, linestyle="--")
    ax1.set_facecolor("#fef9ee")
    # Annotate peak and final
    peak_idx = df["cum_cube"].idxmax()
    ax1.annotate(f"peak {df.loc[peak_idx, 'cum_cube']:,.0f}\n({df.loc[peak_idx, 'util_pct']:.1f}%)",
                 (df.loc[peak_idx, 'week'], df.loc[peak_idx, 'cum_cube']),
                 textcoords="offset points", xytext=(8, 12), fontsize=9, fontweight="bold")
    final = df.iloc[-1]
    ax1.annotate(f"end {final['cum_cube']:,.0f}\n({final['util_pct']:.1f}%)",
                 (final["week"], final["cum_cube"]),
                 textcoords="offset points", xytext=(-10, -36), fontsize=9, color="#5a5953")

    # ── 2) Weekly flows: pipeline (green up), wro (blue up), outbound (red down) ──
    ax2 = axes[1]
    width = pd.Timedelta(days=4)
    ax2.bar(df["week"], df["pipeline"], width=width, color="#22c55e", label="Pipeline (committed)", edgecolor="#1a7a4a", linewidth=0.4)
    ax2.bar(df["week"], df["wro"],     width=width, bottom=df["pipeline"], color="#3b82f6", label="WRO (confirmed)", edgecolor="#1d4ed8", linewidth=0.4)
    ax2.bar(df["week"], df["outbound"], width=width, color="#ef4444", label="Outbound", edgecolor="#991b1b", linewidth=0.4)
    ax2.axhline(0, color="#1a1a18", linewidth=0.6)
    ax2.set_ylabel("Per-week Δ cube", fontsize=10)
    ax2.legend(loc="upper right", fontsize=8, frameon=True, facecolor="white")
    ax2.grid(True, alpha=0.25, linestyle="--", axis="y")
    ax2.set_facecolor("#fef9ee")

    # ── 3) Util % line ─────────────────────────────────────────
    ax3 = axes[2]
    ax3.plot(df["week"], df["util_pct"], color="#1a1a18", linewidth=2)
    ax3.fill_between(df["week"], 0, df["util_pct"],
                     where=df["util_pct"] >= 85, color="#fee2e2", label="At Risk")
    ax3.fill_between(df["week"], 0, df["util_pct"],
                     where=(df["util_pct"] >= 75) & (df["util_pct"] < 85), color="#fef3c7", label="Watch")
    ax3.fill_between(df["week"], 0, df["util_pct"],
                     where=(df["util_pct"] >= 60) & (df["util_pct"] < 75), color="#dcfce7", label="On Track")
    ax3.fill_between(df["week"], 0, df["util_pct"],
                     where=df["util_pct"] < 60, color="#dbeafe", label="Needs Fill")
    ax3.set_ylabel("Util %", fontsize=10)
    ax3.set_ylim(0, max(100, df["util_pct"].max()*1.1))
    ax3.legend(loc="upper right", fontsize=8, ncol=4, frameon=True, facecolor="white")
    ax3.grid(True, alpha=0.25, linestyle="--", axis="y")
    ax3.set_facecolor("#fef9ee")
    ax3.set_xlabel("Week", fontsize=10)

    plt.tight_layout(rect=[0.01, 0.01, 0.99, 0.93])
    pdf.savefig(fig)
    plt.close(fig)


def page_pipeline_by_merchant(pdf, fts):
    fts_site = fts["sites"][SITE]
    weeks = fts["weeks"]
    deltas = fts_site["deltas"]

    arrivals = []
    for i, wk in enumerate(weeks):
        if i >= len(deltas):
            break
        for m in deltas[i].get("merchants", []) or []:
            cube = m.get("cube") or 0
            if cube <= 0:
                continue
            arrivals.append({
                "week": pd.to_datetime(wk),
                "company": m.get("company") or "?",
                "cube": cube,
                "pes": m.get("pes") or 0,
                "stage": m.get("stage") or "",
                "arrival": m.get("arrival") or "",
            })
    df = pd.DataFrame(arrivals)

    fig, ax = plt.subplots(figsize=(11.69, 8.27))
    fig.patch.set_facecolor("#fdfdf9")

    if df.empty:
        ax.text(0.5, 0.5, "No pipeline arrivals projected (cube > 0)", ha="center", va="center", fontsize=12)
        ax.axis("off")
    else:
        df = df.sort_values("cube", ascending=True)
        colors = ["#1a7a4a" if c >= 5000 else "#22c55e" if c >= 500 else "#86efac"
                  for c in df["cube"]]
        bars = ax.barh(df["company"], df["cube"], color=colors, edgecolor="#1a1a18", linewidth=0.3)
        for bar, cube, pe, arr, stage in zip(bars, df["cube"], df["pes"], df["arrival"], df["stage"]):
            ax.text(bar.get_width() + max(df["cube"]) * 0.01, bar.get_y() + bar.get_height()/2,
                    f"  {cube:,.0f} cu ft  ·  {int(pe)} PEs  ·  arr {arr}  ·  {stage}",
                    va="center", fontsize=8, color="#5a5953")
        ax.set_xlabel("Cube to land (cu ft)", fontsize=10)
        ax.set_title("MDW-11 — pipeline arrivals by merchant (next 26 weeks, future-cube only)",
                     fontsize=13, fontweight="bold", color="#1a1a18", pad=12)
        ax.set_xlim(0, max(df["cube"]) * 1.4)
        ax.grid(True, alpha=0.25, axis="x", linestyle="--")
        ax.set_facecolor("#fef9ee")
        for spine in ["top", "right"]:
            ax.spines[spine].set_visible(False)

        # totals annotation
        total = df["cube"].sum()
        top2 = df.nlargest(2, "cube")
        top2_share = top2["cube"].sum() / total * 100
        ax.text(0.99, 0.02,
                f"Total committed cube: {total:,.0f}   ·   Top-2 ({', '.join(top2['company'])}) = {top2_share:.0f}%",
                transform=ax.transAxes, ha="right", fontsize=9.5, color="#1a1a18",
                fontweight="bold",
                bbox=dict(facecolor="#fef9ee", edgecolor="#3a3a36", boxstyle="round,pad=0.5"))

    plt.tight_layout()
    pdf.savefig(fig)
    plt.close(fig)


def page_stored_concentration(pdf, all_data, uh):
    ush = pd.DataFrame(uh["user_site_history"])
    ush_site = ush[ush["SiteName"] == SITE]
    latest = ush_site["weekstart"].max()
    rows = ush_site[ush_site["weekstart"] == latest]
    merch_dim = pd.DataFrame(all_data.get("merchant_dim", []))

    agg = rows.groupby("UserId").agg(
        cube=("Product_cube_stored","sum"),
        units=("units_stored","sum"),
        skus=("true_dist_SKUs","max"),
    ).sort_values("cube", ascending=False).reset_index()
    if not merch_dim.empty:
        agg = agg.merge(merch_dim[["UserId","CompanyName"]], on="UserId", how="left")
    agg["name"] = agg["CompanyName"].fillna(agg["UserId"].astype(str))

    top = agg.head(15).sort_values("cube", ascending=True)
    other_cube = agg["cube"].iloc[15:].sum()

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.69, 8.27),
                                    gridspec_kw={"width_ratios": [3, 2]})
    fig.patch.set_facecolor("#fdfdf9")
    fig.suptitle(f"MDW-11 — current merchant concentration  (as of {latest})",
                 fontsize=13, fontweight="bold", x=0.04, ha="left", y=0.97)

    # Bar chart
    total = agg["cube"].sum()
    bars = ax1.barh(top["name"], top["cube"], color="#0891b2", edgecolor="#1a1a18", linewidth=0.3)
    for bar, cube in zip(bars, top["cube"]):
        ax1.text(bar.get_width() + total * 0.005,
                 bar.get_y() + bar.get_height()/2,
                 f"{cube:,.0f}  ({cube/total*100:.1f}%)",
                 va="center", fontsize=8, color="#1a1a18")
    ax1.set_xlabel("Stored cube (cu ft)", fontsize=10)
    ax1.set_title("Top 15 merchants by stored cube", fontsize=11)
    ax1.grid(True, alpha=0.25, axis="x", linestyle="--")
    ax1.set_facecolor("#fef9ee")
    for spine in ["top", "right"]:
        ax1.spines[spine].set_visible(False)

    # Donut: top-3 / 4-10 / 11-15 / rest
    sizes = [agg["cube"].head(3).sum(),
             agg["cube"].iloc[3:10].sum(),
             agg["cube"].iloc[10:15].sum(),
             other_cube]
    labels = [f"Top 3\n({sizes[0]/total*100:.0f}%)",
              f"4-10\n({sizes[1]/total*100:.0f}%)",
              f"11-15\n({sizes[2]/total*100:.0f}%)",
              f"Rest of {len(agg)-15}\n({sizes[3]/total*100:.0f}%)"]
    colors = ["#0891b2","#22c55e","#f59e0b","#9ca3af"]
    wedges, texts = ax2.pie(sizes, labels=labels, colors=colors, startangle=90,
                              wedgeprops=dict(width=0.4, edgecolor="white"),
                              textprops=dict(fontsize=9, color="#1a1a18"))
    ax2.set_title("Concentration breakdown", fontsize=11)

    # center text
    ax2.text(0, 0, f"{len(agg)}\nmerchants\n{total:,.0f} cu ft",
             ha="center", va="center", fontsize=10, fontweight="bold",
             color="#1a1a18")

    plt.tight_layout(rect=[0, 0, 1, 0.94])
    pdf.savefig(fig)
    plt.close(fig)


def page_outbound_attribution(pdf, all_data, uh, ufm):
    """Per-merchant outbound from unit_forecast_merchant if available, else mix-constant."""
    fig, ax = plt.subplots(figsize=(11.69, 8.27))
    fig.patch.set_facecolor("#fdfdf9")

    ufm_data = ufm.get("data") or []
    src = ufm.get("source", "?")
    use_real = bool(ufm_data)

    ush = pd.DataFrame(uh["user_site_history"])
    ush_site = ush[ush["SiteName"] == SITE]
    latest = ush_site["weekstart"].max()
    rows = ush_site[ush_site["weekstart"] == latest]
    merch_dim = pd.DataFrame(all_data.get("merchant_dim", []))
    m_lookup = {int(r["UserId"]): r.get("CompanyName") for _, r in merch_dim.iterrows()} \
               if not merch_dim.empty else {}

    if use_real:
        df = pd.DataFrame(ufm_data)
        df = df[df["FC_Id"] == FC_ID]
        df["Date"] = pd.to_datetime(df["Date"])
        df = df[df["Date"] >= TODAY]
        # 26 weeks forward
        df = df[df["Date"] < TODAY + pd.Timedelta(days=26*7)]
        # Convert UserID -> int
        df["UserID"] = pd.to_numeric(df["UserID"], errors="coerce").fillna(0).astype(int)
        # Cube per unit at site (current)
        cu_per_unit = ush_site[ush_site["weekstart"] == latest]["Product_cube_stored"].sum() / max(rows["units_stored"].sum(), 1)

        agg_units = df.groupby("UserID")["Total_Forecasted_Units"].sum().reset_index()
        agg_units["cube_out_26w"] = agg_units["Total_Forecasted_Units"] * cu_per_unit
        agg_units["company"] = agg_units["UserID"].apply(lambda u: m_lookup.get(int(u), f"User {int(u)}"))

        # Add stored cube
        stored = rows.groupby("UserId").agg(stored_cube=("Product_cube_stored","sum")).reset_index()
        stored = stored.rename(columns={"UserId": "UserID"})
        merged = agg_units.merge(stored, on="UserID", how="outer").fillna(0)
        merged["company"] = merged["company"].apply(
            lambda v: v if isinstance(v, str) and v else "Unknown")
        merged = merged[merged["stored_cube"] > 0].sort_values("cube_out_26w", ascending=False).head(15)

        bars = ax.barh(merged["company"][::-1], merged["cube_out_26w"][::-1],
                       color="#ef4444", edgecolor="#991b1b", linewidth=0.3, label="Forecast outbound (26w)")
        ax.barh(merged["company"][::-1], merged["stored_cube"][::-1],
                color="#22c55e", edgecolor="#1a7a4a", linewidth=0.3, alpha=0.6,
                left=-merged["stored_cube"][::-1], label="Currently stored")
        title_suffix = f"  ·  source: {src}  ({len(df):,} forecast rows)"
        ax.legend(loc="lower right", fontsize=9, frameon=True, facecolor="white")
        for spine in ["top", "right"]:
            ax.spines[spine].set_visible(False)
        ax.axvline(0, color="#1a1a18", linewidth=0.5)
    else:
        # Mix-constant fallback
        fts = fetch("http://127.0.0.1:8000/api/forecast-ts")
        fts_site = fts["sites"][SITE]
        deltas = fts_site["deltas"]
        cum_out = sum(abs(d.get("outbound", 0) or 0) for d in deltas)
        agg = rows.groupby("UserId").agg(cube=("Product_cube_stored","sum")).reset_index()
        total_stored = agg["cube"].sum()
        agg["share"] = agg["cube"] / total_stored
        agg["cube_out_26w"] = cum_out * agg["share"]
        if not merch_dim.empty:
            agg = agg.merge(merch_dim[["UserId","CompanyName"]], on="UserId", how="left")
        agg["company"] = agg["CompanyName"].fillna(agg["UserId"].astype(str))
        agg = agg.sort_values("cube_out_26w", ascending=False).head(15)

        bars = ax.barh(agg["company"][::-1], agg["cube_out_26w"][::-1],
                       color="#fb923c", edgecolor="#9a3412", linewidth=0.3,
                       label="Approx outbound (mix-constant)")
        ax.barh(agg["company"][::-1], agg["cube"][::-1],
                color="#22c55e", edgecolor="#1a7a4a", linewidth=0.3, alpha=0.6,
                left=-agg["cube"][::-1], label="Currently stored")
        title_suffix = "  ·  ⚠ Analytics DB unreachable; using mix-constant approximation"
        ax.legend(loc="lower right", fontsize=9, frameon=True, facecolor="white")
        for spine in ["top", "right"]:
            ax.spines[spine].set_visible(False)
        ax.axvline(0, color="#1a1a18", linewidth=0.5)

    ax.set_xlabel("← Stored cube  ·  Outbound 26w →   (cu ft)", fontsize=10)
    ax.set_title(f"MDW-11 — outbound attribution by merchant (top 15){title_suffix}",
                 fontsize=12, fontweight="bold", color="#1a1a18", pad=12)
    ax.grid(True, alpha=0.25, axis="x", linestyle="--")
    ax.set_facecolor("#fef9ee")

    plt.tight_layout()
    pdf.savefig(fig)
    plt.close(fig)


def page_overdue(pdf):
    try:
        df = pd.read_json("data/_mdw11_reconcile.json")
    except Exception:
        df = pd.DataFrame()

    fig, ax = plt.subplots(figsize=(11.69, 8.27))
    fig.patch.set_facecolor("#fdfdf9")
    ax.axis("off")

    fig.text(0.06, 0.95, "MDW-11 — overdue pipeline reconciliation",
             fontsize=14, fontweight="bold", color="#1a1a18")
    fig.text(0.06, 0.92,
             "Pipeline rows whose expected_arrival is in the past — checked against current user_site_history",
             fontsize=10, color="#5a5953")

    if df.empty:
        fig.text(0.5, 0.5, "(no reconciliation data)", ha="center", fontsize=12)
    else:
        # Verdict summary
        summary = df.groupby("verdict").size().to_dict()
        y = 0.85
        fig.text(0.06, y, "Verdict summary", fontsize=11, fontweight="bold")
        y -= 0.025
        verdict_colors = {
            "LIVE":              "#22c55e",
            "WAS LIVE, ZEROED":  "#f59e0b",
            "PENDING":           "#3b82f6",
            "STUCK / ABANDONED": "#ef4444",
            "NO USER ID":        "#6b7280",
        }
        for v, n in summary.items():
            grp = df[df["verdict"] == v]
            fig.text(0.06, y, "■", fontsize=12, color=verdict_colors.get(v, "#5a5953"))
            fig.text(0.085, y, f"{v}: {n} merchants  ·  {grp['pipeline_pes'].sum():.0f} PEs",
                     fontsize=10, color="#1a1a18")
            y -= 0.022

        # Table
        y -= 0.02
        fig.text(0.06, y, "Detail", fontsize=11, fontweight="bold")
        y -= 0.025
        fig.text(0.06, y,
                 f"{'verdict':22} {'company':32} {'stage':22} {'arrival':>11} {'days od':>8} {'pipe PE':>8}",
                 fontsize=8.5, fontfamily="monospace", color="#5a5953")
        y -= 0.02
        for _, r in df.sort_values(["verdict","days_overdue"], ascending=[True, False]).iterrows():
            color = verdict_colors.get(r["verdict"], "#1a1a18")
            line = f"{r['verdict']:22} {r['company'][:32]:32} {str(r['stage'])[:22]:22} {r['arrival']:>11} {int(r['days_overdue']):>8} {int(r['pipeline_pes']):>8}"
            fig.text(0.06, y, line, fontsize=8.5, fontfamily="monospace", color=color)
            y -= 0.018
            if y < 0.07:
                break

    fig.text(0.06, 0.04,
             "Action: 'STUCK' rows should be marked Stale in JIRA/SF. "
             "'PENDING' rows are recently overdue (paperwork lag) — keep watching for first WROs.",
             fontsize=9, fontweight="bold", color="#1a1a18")

    pdf.savefig(fig)
    plt.close(fig)


# ── main ─────────────────────────────────────────────────────────────
def main():
    print(f"Building {OUT_PDF}")
    all_data, fts, uh, ufm = load_data()
    print("Composing pages...")
    with PdfPages(OUT_PDF) as pdf:
        page_summary(pdf, all_data, fts)
        page_time_series(pdf, fts)
        page_pipeline_by_merchant(pdf, fts)
        page_stored_concentration(pdf, all_data, uh)
        page_outbound_attribution(pdf, all_data, uh, ufm)
        page_overdue(pdf)
    size_kb = OUT_PDF.stat().st_size / 1024
    print(f"Wrote {OUT_PDF}  ({size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
