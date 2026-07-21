"""Merchant-level storage-position diff between two gastank fully_normalized builds.

Compares the two most recent data/gastank_v2_<date>_fully_normalized.xlsx files
(override with --old / --new) at (UserId, SiteName) grain plus an optional
older reference build (--ref) for a third "Now" column.

Per merchant-site row:
  - Now PE / Vol Cuft in old vs new build (actual storage-position change)
  - Peak PE and horizon-end (last month) PE in old vs new (projection change)
  - bucket transition, manual_flat flag, appeared / dropped
  - driver classification (heuristic, for triage ordering):
      manual flat / new pipeline arrival / removed / real inventory move
      / projection change / stable

Outputs:
  data/storage_position_diff_<newdate>.xlsx   (full grain + rollups)
  data/storage_position_diff_<newdate>.html   (self-contained, sortable)
"""
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import argparse
import html as _html
import re
from datetime import datetime
from pathlib import Path

import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"
FN_RE = re.compile(r"gastank_v2_(\d{4}-\d{2}-\d{2})_fully_normalized\.xlsx$")

# Now-position move worth calling a real move (PE)
MOVE_PE = 25.0
# Forward-projection move worth calling a projection change (PE)
PROJ_PE = 50.0


def _dated_builds():
    out = []
    for p in DATA.glob("gastank_v2_*_fully_normalized.xlsx"):
        m = FN_RE.search(p.name)
        if m:
            out.append((m.group(1), p))
    return sorted(out)


def _load(path: Path) -> pd.DataFrame:
    mm = pd.read_excel(path, sheet_name="merchant_mom")
    mm["UserId"] = pd.to_numeric(mm["UserId"], errors="coerce")
    mm = mm[mm["UserId"].notna()]
    mm["PE"] = pd.to_numeric(mm["PE"], errors="coerce").fillna(0.0)
    mm["Vol Cuft"] = pd.to_numeric(mm["Vol Cuft"], errors="coerce").fillna(0.0)
    return mm


def _pivot(mm: pd.DataFrame):
    months = [m for m in dict.fromkeys(mm["Month"]) if isinstance(m, str)]
    fut = [m for m in months if m != "Now"]
    key = ["UserId", "SiteName"]
    pe = mm.pivot_table(index=key, columns="Month", values="PE", aggfunc="sum", fill_value=0.0)
    pe = pe.reindex(columns=months, fill_value=0.0)
    vol = mm.pivot_table(index=key, columns="Month", values="Vol Cuft", aggfunc="sum", fill_value=0.0)
    meta_cols = ["CompanyName", "bucket"] + (["manual_flat"] if "manual_flat" in mm.columns else [])
    meta = mm.groupby(key).agg({c: "first" for c in meta_cols})
    out = pd.DataFrame(index=pe.index)
    out["now_pe"] = pe.get("Now", 0.0)
    out["peak_pe"] = pe[fut].max(axis=1) if fut else 0.0
    out["end_pe"] = pe[fut[-1]] if fut else 0.0
    out["now_vol"] = vol.get("Now", 0.0)
    for c in meta_cols:
        out[c] = meta[c]
    if "manual_flat" not in out.columns:
        out["manual_flat"] = False
    out["end_month"] = fut[-1] if fut else "?"
    return out


def _classify(r) -> str:
    if r["dropped"]:
        return "removed"
    if r.get("manual_flat_new") is True:  # outer-join NaN is truthy — guard explicitly
        return "manual flat"
    if r["appeared"]:
        return "new pipeline arrival" if r.get("bucket_new") == "pipeline_only" else "new merchant-site"
    if r["dropped"]:
        return "removed"
    if abs(r["d_now_pe"]) >= MOVE_PE:
        return "inventory move " + ("up" if r["d_now_pe"] > 0 else "down")
    if abs(r["d_end_pe"]) >= PROJ_PE or abs(r["d_peak_pe"]) >= PROJ_PE:
        return "projection change " + ("up" if r["d_end_pe"] >= 0 else "down")
    return "stable"


def _fill_flags(df: pd.DataFrame) -> pd.DataFrame:
    df["manual_flat_new"] = df["manual_flat_new"].map(lambda v: v is True)
    return df


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old"); ap.add_argument("--new"); ap.add_argument("--ref")
    args = ap.parse_args()

    builds = _dated_builds()
    if args.new:
        new_date, new_path = FN_RE.search(Path(args.new).name).group(1), Path(args.new)
    else:
        new_date, new_path = builds[-1]
    if args.old:
        old_date, old_path = FN_RE.search(Path(args.old).name).group(1), Path(args.old)
    else:
        cand = [b for b in builds if b[0] < new_date]
        old_date, old_path = cand[-1]
    ref_date = ref_path = None
    if args.ref:
        ref_date, ref_path = FN_RE.search(Path(args.ref).name).group(1), Path(args.ref)

    print(f"old: {old_path.name}\nnew: {new_path.name}" + (f"\nref: {ref_path.name}" if ref_path else ""))
    old = _pivot(_load(old_path))
    new = _pivot(_load(new_path))

    df = old.join(new, how="outer", lsuffix="_old", rsuffix="_new")
    for c in ["now_pe_old", "now_pe_new", "peak_pe_old", "peak_pe_new",
              "end_pe_old", "end_pe_new", "now_vol_old", "now_vol_new"]:
        df[c] = df[c].fillna(0.0)
    df["appeared"] = df["bucket_old"].isna() & df["bucket_new"].notna()
    df["dropped"] = df["bucket_new"].isna() & df["bucket_old"].notna()
    df["CompanyName"] = df["CompanyName_new"].fillna(df["CompanyName_old"])
    df["d_now_pe"] = (df["now_pe_new"] - df["now_pe_old"]).round(1)
    df["d_now_vol"] = (df["now_vol_new"] - df["now_vol_old"]).round(0)
    df["d_peak_pe"] = (df["peak_pe_new"] - df["peak_pe_old"]).round(1)
    df["d_end_pe"] = (df["end_pe_new"] - df["end_pe_old"]).round(1)
    df["bucket_change"] = (df["bucket_old"].fillna("—") + " → " + df["bucket_new"].fillna("—")
                           ).where(df["bucket_old"].fillna("") != df["bucket_new"].fillna(""), "")
    df = _fill_flags(df)
    df["driver"] = df.apply(_classify, axis=1)

    if ref_path is not None:
        ref = _pivot(_load(ref_path))[["now_pe"]].rename(columns={"now_pe": f"now_pe_{ref_date}"})
        df = df.join(ref, how="left")
        df[f"now_pe_{ref_date}"] = df[f"now_pe_{ref_date}"].fillna(0.0)

    df = df.reset_index()
    end_month = new["end_month"].iloc[0] if len(new) else "?"

    # ── rollups ──────────────────────────────────────────────────────────────
    net = {
        "now_pe_old": df["now_pe_old"].sum(), "now_pe_new": df["now_pe_new"].sum(),
        "end_pe_old": df["end_pe_old"].sum(), "end_pe_new": df["end_pe_new"].sum(),
        "movers_up": int(((df["d_now_pe"] >= MOVE_PE)).sum()),
        "movers_down": int(((df["d_now_pe"] <= -MOVE_PE)).sum()),
        "appeared": int(df["appeared"].sum()), "dropped": int(df["dropped"].sum()),
    }
    site = df.groupby("SiteName").agg(
        merchants=("UserId", "nunique"),
        now_pe_old=("now_pe_old", "sum"), now_pe_new=("now_pe_new", "sum"),
        d_now_pe=("d_now_pe", "sum"),
        end_pe_old=("end_pe_old", "sum"), end_pe_new=("end_pe_new", "sum"),
        d_end_pe=("d_end_pe", "sum"),
    ).round(0).sort_values("d_now_pe", key=abs, ascending=False)

    keep = ["UserId", "SiteName", "CompanyName", "bucket_old", "bucket_new", "bucket_change",
            "driver", "manual_flat_new",
            "now_pe_old", "now_pe_new", "d_now_pe", "now_vol_old", "now_vol_new", "d_now_vol",
            "peak_pe_old", "peak_pe_new", "d_peak_pe", "end_pe_old", "end_pe_new", "d_end_pe"]
    if ref_path is not None:
        keep.insert(9, f"now_pe_{ref_date}")
    grain = df[keep].sort_values("d_now_pe", key=abs, ascending=False)

    xlsx = DATA / f"storage_position_diff_{new_date}.xlsx"
    with pd.ExcelWriter(xlsx, engine="openpyxl") as xw:
        pd.DataFrame([{"old_build": old_path.name, "new_build": new_path.name,
                       "ref_build": ref_path.name if ref_path else "",
                       "generated": datetime.now().isoformat(timespec="seconds"),
                       "end_month": end_month, **net}]).T.to_excel(xw, sheet_name="summary", header=False)
        grain.to_excel(xw, sheet_name="merchant_grain", index=False)
        site.to_excel(xw, sheet_name="site_rollup")
    print(f"wrote {xlsx.name}")

    # ── HTML (self-contained, sortable) ─────────────────────────────────────
    def fmt(v, dec=0):
        return f"{v:+,.{dec}f}" if isinstance(v, float) and v != 0 else (f"{v:,.{dec}f}" if isinstance(v, (int, float)) else _html.escape(str(v)))

    show = grain[abs(grain["d_now_pe"]) + abs(grain["d_end_pe"]) + abs(grain["d_peak_pe"]) >= 5.0]
    cols = [("CompanyName", "Merchant"), ("SiteName", "Site"), ("driver", "Driver"),
            ("bucket_change", "Bucket Δ"),
            ("now_pe_old", f"Now PE {old_date}"), ("now_pe_new", f"Now PE {new_date}"), ("d_now_pe", "Δ Now PE"),
            ("d_now_vol", "Δ Now cuft"),
            ("peak_pe_old", "Peak old"), ("peak_pe_new", "Peak new"), ("d_peak_pe", "Δ Peak"),
            ("end_pe_old", f"{end_month} old"), ("end_pe_new", f"{end_month} new"), ("d_end_pe", f"Δ {end_month}")]
    rows_html = []
    for _, r in show.iterrows():
        tds = []
        for c, _h in cols:
            v = r[c]
            cls = ""
            if c.startswith("d_") and isinstance(v, float):
                cls = ' class="up"' if v > 0 else (' class="dn"' if v < 0 else "")
            if isinstance(v, float):
                tds.append(f"<td{cls} data-v='{v}'>{v:+,.0f}</td>" if c.startswith("d_") else f"<td{cls} data-v='{v}'>{v:,.0f}</td>")
            else:
                tds.append(f"<td>{_html.escape(str(v)) if pd.notna(v) else ''}</td>")
        rows_html.append("<tr>" + "".join(tds) + "</tr>")

    site_rows = "".join(
        f"<tr><td>{_html.escape(str(s))}</td><td data-v='{r.merchants}'>{r.merchants:,.0f}</td>"
        f"<td data-v='{r.now_pe_old}'>{r.now_pe_old:,.0f}</td><td data-v='{r.now_pe_new}'>{r.now_pe_new:,.0f}</td>"
        f"<td data-v='{r.d_now_pe}' class='{'up' if r.d_now_pe>0 else 'dn' if r.d_now_pe<0 else ''}'>{r.d_now_pe:+,.0f}</td>"
        f"<td data-v='{r.end_pe_old}'>{r.end_pe_old:,.0f}</td><td data-v='{r.end_pe_new}'>{r.end_pe_new:,.0f}</td>"
        f"<td data-v='{r.d_end_pe}' class='{'up' if r.d_end_pe>0 else 'dn' if r.d_end_pe<0 else ''}'>{r.d_end_pe:+,.0f}</td></tr>"
        for s, r in site.iterrows())

    page = f"""<!doctype html><html><head><meta charset="utf-8">
<title>Storage position diff {old_date} → {new_date}</title><style>
body{{font-family:'Segoe UI',system-ui,sans-serif;background:#14161a;color:#e8e9eb;margin:0;padding:24px}}
h1{{font-size:20px}} h2{{font-size:15px;margin-top:28px;color:#9aa0aa}}
.tiles{{display:flex;gap:14px;flex-wrap:wrap;margin:18px 0}}
.tile{{background:#1e2128;border:1px solid #333842;border-radius:10px;padding:12px 18px;min-width:150px}}
.tile b{{display:block;font-size:22px;margin-top:4px}} .tile small{{color:#9aa0aa}}
table{{border-collapse:collapse;width:100%;font-size:12.5px}}
th,td{{padding:5px 9px;border-bottom:1px solid #2a2e37;text-align:right;white-space:nowrap}}
th{{background:#1e2128;cursor:pointer;position:sticky;top:0}}
td:first-child,th:first-child,td:nth-child(2),th:nth-child(2),td:nth-child(3),th:nth-child(3),td:nth-child(4),th:nth-child(4){{text-align:left}}
.up{{color:#4cc38a}} .dn{{color:#f2555a}}
input{{background:#262a33;border:1px solid #333842;color:#e8e9eb;border-radius:6px;padding:6px 10px;width:280px;margin:8px 0}}
.wrap{{overflow-x:auto;max-height:70vh;overflow-y:auto;border:1px solid #333842;border-radius:8px}}
</style></head><body>
<h1>Storage position — merchant-level diff <span style="color:#9aa0aa">{old_date} → {new_date}</span></h1>
<div class="tiles">
<div class="tile"><small>Network Now PE</small><b>{net['now_pe_new']:,.0f}</b><small>{net['now_pe_old']:,.0f} before · {net['now_pe_new']-net['now_pe_old']:+,.0f}</small></div>
<div class="tile"><small>Network {end_month} PE</small><b>{net['end_pe_new']:,.0f}</b><small>{net['end_pe_old']:,.0f} before · {net['end_pe_new']-net['end_pe_old']:+,.0f}</small></div>
<div class="tile"><small>Now movers ≥{MOVE_PE:.0f} PE</small><b>{net['movers_up']}▲ / {net['movers_down']}▼</b><small>of {len(df):,} merchant-sites</small></div>
<div class="tile"><small>Appeared / dropped</small><b>{net['appeared']} / {net['dropped']}</b><small>merchant-sites</small></div>
</div>
<h2>Per-site rollup (sorted by |Δ Now PE|)</h2>
<div class="wrap"><table id="t2"><thead><tr><th>Site</th><th>Merchants</th><th>Now old</th><th>Now new</th><th>Δ Now</th><th>{end_month} old</th><th>{end_month} new</th><th>Δ {end_month}</th></tr></thead><tbody>{site_rows}</tbody></table></div>
<h2>Merchant-site changes (|Δ| ≥ 5 PE anywhere; {len(show):,} of {len(df):,} rows — full grain in the xlsx)</h2>
<input id="q" placeholder="filter merchant / site / driver…">
<div class="wrap"><table id="t1"><thead><tr>{''.join(f'<th>{h}</th>' for _, h in cols)}</tr></thead><tbody>{''.join(rows_html)}</tbody></table></div>
<script>
document.querySelectorAll('th').forEach((th)=>th.addEventListener('click',()=>{{
 const tb=th.closest('table').tBodies[0], i=[...th.parentNode.children].indexOf(th);
 const dir=th.dataset.d==='1'?-1:1; th.dataset.d=dir===1?'1':'-1';
 [...tb.rows].sort((a,b)=>{{const x=a.cells[i].dataset.v,y=b.cells[i].dataset.v;
  return x!==undefined&&y!==undefined?dir*(parseFloat(x)-parseFloat(y)):dir*a.cells[i].textContent.localeCompare(b.cells[i].textContent);}})
  .forEach(r=>tb.appendChild(r));}}));
document.getElementById('q').addEventListener('input',e=>{{const q=e.target.value.toLowerCase();
 document.querySelectorAll('#t1 tbody tr').forEach(r=>r.style.display=r.textContent.toLowerCase().includes(q)?'':'none');}});
</script></body></html>"""
    out_html = DATA / f"storage_position_diff_{new_date}.html"
    out_html.write_text(page, encoding="utf-8")
    print(f"wrote {out_html.name} ({out_html.stat().st_size/1024:.0f} KB)")

    # console digest for the chat summary
    print(f"\nNETWORK Now PE: {net['now_pe_old']:,.0f} -> {net['now_pe_new']:,.0f} ({net['now_pe_new']-net['now_pe_old']:+,.0f})")
    print(f"NETWORK {end_month} PE: {net['end_pe_old']:,.0f} -> {net['end_pe_new']:,.0f} ({net['end_pe_new']-net['end_pe_old']:+,.0f})")
    print(f"\n=== top 20 Now-position movers ===")
    print(grain.head(20)[["CompanyName", "SiteName", "driver", "now_pe_old", "now_pe_new", "d_now_pe"]].to_string(index=False))
    proj = grain[grain["driver"].str.startswith("projection")].sort_values("d_end_pe", key=abs, ascending=False)
    print(f"\n=== top 15 projection movers ({end_month}) ===")
    print(proj.head(15)[["CompanyName", "SiteName", "end_pe_old", "end_pe_new", "d_end_pe"]].to_string(index=False))
    print(f"\n=== appeared ({net['appeared']}) top by peak ===")
    ap_ = grain[grain["driver"].isin(["new pipeline arrival", "new merchant-site"])].nlargest(12, "peak_pe_new")
    print(ap_[["CompanyName", "SiteName", "driver", "peak_pe_new"]].to_string(index=False))
    print(f"\n=== dropped ({net['dropped']}) top by old peak ===")
    dr_ = grain[grain["driver"] == "removed"].nlargest(12, "peak_pe_old")
    print(dr_[["CompanyName", "SiteName", "now_pe_old", "peak_pe_old"]].to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
