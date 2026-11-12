"""Single source of truth for the open-WRO book the projections run on.

WHY THIS EXISTS (2026-11-02, user directive — "the Realtime Storage Optimiser has the
correct inbound WRO data, make sure we are using it").

Until now every consumer read the cached `inbound_wro` sheet, which `queries/inbound_wro.sql`
builds by multiplying WRO units by each SKU's FACT_Item dims:

    Inbound_Cube = SUM(Units x (LengthDec x WidthDec x HeightDec) x 0.00058)

That is the SAME dims-derived quantity this project has spent months proving is corrupt for a
long tail of merchants (AMOS, Paperlike, and the 56 rows `data_quality.add_dims_flags` still
flags on every build). The WRO floor in `wro_commitment.py` had to EXCLUDE dims-suspect rows
for exactly that reason — bad cube cannot be allowed to justify releasing the cap that exists
to contain bad cube. Which left those merchants with no floor at all.

The Power BI "IB Forecast" semantic model carries the number the inbound team actually plans
against: `Est Pallets`, computed in the model from each SKU's recorded **pallet pack**, not
from its dims. It is a direct count of pallet positions, so it is immune to the dims fault by
construction. `storage_optimizer/pbi_client.py --export` evaluates that measure over the
model and writes `wro_from_pbi.xlsx` — seconds, no Synapse cost, and it is the same book the
team reads. `queries/inbound_wro_pbi.sql` records the attempt to rebuild the measure in SQL
and why it was abandoned (14.6% of units have a pallet pack; the report's pallets are neither
units/pack nor a fixed cu ft).

MEASURED ON THE 2026-11-02 BOOK — the two sources, reconciled:

    units        sheet 42,185,425   PBI 42,209,701        -0.1%   (same WROs)
    in-window PE sheet     62,967   PBI     52,273       -17.0%   (same dates, see below)
    pairs        1,899 common, 18 sheet-only (258 PE, all Hub rows), 0 PBI-only

Units agree to a tenth of a percent, so this is not a different population of WROs — it is
the same book with a sound PE basis instead of a dims-derived one. The disagreement is
concentrated exactly where the dims fault is: MDW-14 uid=397632 reads 2,265 PE from cube
against 186 PE of booked pallets (12.2x), ABE-4 uid=356420 4.1x, ABE-5 uid=370145 3.9x. The
median common pair is 0.83x, i.e. the sheet UNDERSTATES a typical merchant and the aggregate
overstatement is carried by a handful of corrupted ones — the signature of dims poison, not
of a systematic conversion difference.

Three further things the sheet cannot give:
  * Real ETAs. The sheet snaps every past-due WRO to the current week start (the CASE at the
    end of inbound_wro.sql), so a 50-day-late WRO is indistinguishable from one booked for
    tomorrow. 22,058 PE / 18.0M units — over a third of the book — is past due.
  * Hub resolution. Three sheet sites are Hubs (NA-12, NA-26, NA-28) whose WROs never resolve
    to a destination FC. The model's `FinalDest` resolves them through the transfer plan.
  * WRO identity, load type, appointment flag and new-SKU counts, per WRO.

OVERDUE POLICY. Switching the basis and the date treatment at once would confound the two,
so the default here REPRODUCES what the sheet does today (`snap`): past-due WROs are dated to
today and stay in the book. That makes this change basis-only and measurable in isolation.
`WRO_OVERDUE_POLICY` selects another:

    snap            (default)  past-due -> today; nothing is lost. Matches inbound_wro.sql.
    keep                       real ETA kept. Past-due months are outside the forward window,
                               so the gastank's `Date >= today` filter drops them: -22,058 PE.
    drop                       past-due removed explicitly. Same effect as `keep`, stated.
    phase                      past-due is spread across the months the MEASURED receiving
                               curve says it lands in, conditioned on each WRO's own age.
                               Nothing is created or lost (PE, units and SKUs all tie out
                               exactly). On the 2026-11-10 book this takes 7,300 PE out of
                               November (41,069 -> 33,769) and puts it into Dec (6,952 ->
                               11,604) and Jan (2,786 -> 4,084). Costs row count: the book
                               goes 9,642 -> 61,563 rows, since each past-due WRO becomes one
                               fragment per month it may land in. Needs the cached lag curve;
                               without it, falls back to snap rather than guessing a spread.
    snap:<days>                past-due younger than <days> is snapped, older is dropped —
                               the age cutoff `planning_v2` already applies to pipeline rows
                               (STUCK at 60 days). On this book: snap:60 keeps 21,025 PE and
                               drops 1,032 PE across 442 rows.

Choosing between them is an ops judgement about whether a late WRO is still coming, so it is
left as a setting rather than decided here.

FRESHNESS. The Power BI export is a file on disk, refreshed by hand or by `refresh_all.py`,
while the sheet is rebuilt on every chain run. A stale export would be worse than a fresh
sheet, so one older than WRO_PBI_MAX_AGE_DAYS (default 7) is refused with a loud message and
the sheet is used instead. Age is always reported, never silently accepted.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parent.parent / "data"
EXCEL_FILE = DATA / "fallback.xlsx"

# The optimiser project writes the export next to its own code. Kept as a default rather than
# a hard dependency: WRO_PBI_PATH overrides it, and a missing file falls back to the sheet.
DEFAULT_PBI_PATH = (Path.home() / "OneDrive - ShipBob Inc" / "Desktop" /
                    "Advanced AI projects" / "storage_optimizer" / "wro_from_pbi.xlsx")

MAX_AGE_DAYS = float(os.environ.get("WRO_PBI_MAX_AGE_DAYS", "7"))
CUFT_PER_PE = 60.0          # imported rather than redeclared where pe_factors is available

# The schema every consumer already expects, in the sheet's own column order.
SHEET_COLS = ["Date", "SiteName", "FulfillmentCenterId", "UserId",
              "Inbound_SKUs", "Inbound_Units", "Inbound_Cube"]


def _pbi_path() -> Path | None:
    """The export to read: WRO_PBI_PATH, else the optimiser's own output."""
    env = os.environ.get("WRO_PBI_PATH", "").strip()
    if env:
        p = Path(env)
        return p if p.exists() else None
    return DEFAULT_PBI_PATH if DEFAULT_PBI_PATH.exists() else None


def _site_fc_map(universe: pd.DataFrame | None = None) -> dict[str, int]:
    """SiteName -> FulfillmentCenterId, from universe with the WRO sheet as a second source.

    `aggregate_wro_by_month` keys on (UserId, FulfillmentCenterId), but the Power BI book
    carries the destination by name. Both sheets hold a clean 1:1 mapping (checked
    2026-11-02: 76 sites, none with two ids), so either resolves it.
    """
    out: dict[str, int] = {}
    for sheet, frame in (("universe", universe), ("inbound_wro", None)):
        try:
            df = frame if frame is not None else pd.read_excel(
                EXCEL_FILE, sheet_name=sheet, engine="openpyxl")
        except Exception:
            continue
        if df is None or df.empty or not {"SiteName", "FulfillmentCenterId"} <= set(df.columns):
            continue
        ids = pd.to_numeric(df["FulfillmentCenterId"], errors="coerce")
        for s, i in zip(df["SiteName"], ids):
            if pd.notna(i) and isinstance(s, str) and s.strip():
                out.setdefault(s.strip(), int(i))
    return out


SKU_CUBE = (Path(__file__).resolve().parent.parent / "data" / ".gastank_v2_cache"
            / "wro_sku_cube.pkl")
# merchant (default) | sku | sku_min. See _apply_sku_cube for why plain `sku`
# is NOT the default despite being the more principled basis.
CUBE_BASIS = os.environ.get("WRO_CUBE_BASIS", "merchant").strip().lower()


def _apply_sku_cube(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Re-price each WRO per SKU, keeping the merchant average where it must.

    The Power BI `Est Pallets` applies ONE cu ft/unit per merchant, so it is
    correct on average and wrong on every line: NewlyNamed's 110,068 units of
    stickers and inserts price at their blended 0.168 cu ft/unit and book 309.1
    PE against a real 10.3.

    Per WRO: units we can price per-SKU use their own dims (substituted only
    where those dims are physically impossible — see queries/wro_sku_cube.sql);
    **every remaining unit keeps the merchant-average rate**, because a SKU new
    to the network has no footprint and often no dims, and the merchant average
    is then the only information there is. That is what the Power BI measure
    does, and it is right when it is all that is available. 27.1% of booked
    units are new-to-network and 11.7% have no usable dims at all, so the
    fallback is load-bearing, not a corner case.

    A WRO absent from the per-SKU frame keeps its book cube untouched.
    """
    info = {"basis": CUBE_BASIS}
    if not SKU_CUBE.exists():
        logger.warning("WRO_CUBE_BASIS=sku but %s is missing - keeping the "
                       "merchant-average basis rather than guessing", SKU_CUBE)
        return df, {"basis": "merchant (per-SKU frame missing)"}
    try:
        sku = pd.read_pickle(SKU_CUBE)
    except Exception as exc:
        logger.warning("per-SKU cube unreadable (%s) - keeping merchant basis", exc)
        return df, {"basis": "merchant (unreadable)"}
    if "WroId" not in df.columns:
        return df, {"basis": "merchant (book has no WroId)"}

    sku = sku.groupby("RequestID").agg(
        units_total=("units_total", "sum"), units_priced=("units_priced", "sum"),
        cuft_priced=("cuft_priced", "sum")).reset_index()
    m = df.merge(sku, left_on="WroId", right_on="RequestID", how="left")

    units = pd.to_numeric(m["Inbound_Units"], errors="coerce").fillna(0.0)
    cube = pd.to_numeric(m["Inbound_Cube"], errors="coerce").fillna(0.0)
    rate = (cube / units.where(units > 0)).fillna(0.0)      # the merchant average
    priced = pd.to_numeric(m["units_priced"], errors="coerce").fillna(0.0)
    total = pd.to_numeric(m["units_total"], errors="coerce").fillna(0.0)
    have = m["cuft_priced"].notna() & (total > 0)

    # Scale the per-SKU cube to the units THIS row carries: the book is one row
    # per (WRO, site) while the per-SKU frame is one per WRO, and a WRO split
    # across destinations must not be priced at the whole order's cube.
    share = (units / total.where(total > 0)).clip(upper=1.0).fillna(1.0)
    new_cube = (pd.to_numeric(m["cuft_priced"], errors="coerce").fillna(0.0) * share
                + (units - priced * share).clip(lower=0.0) * rate)
    if CUBE_BASIS == "sku_min":
        # Take the per-SKU figure ONLY where it is LOWER than the merchant
        # average. ONE-SIDED, and deliberately so: every dims failure this
        # project has proved is an OVERSTATEMENT (AMOS case-vs-each, Paperlike
        # millimetres, the 295 physically-impossible SKUs dims_outliers names).
        # No understated-dims case has ever been found. So a per-SKU figure that
        # comes in BELOW the merchant average is evidence the average is too
        # coarse; one that comes in ABOVE it is more likely bad dims than a real
        # oversize item. This is a judgement about which error is documented,
        # not a symmetric rule, and it is the reason `sku` is not the default.
        new_cube = pd.concat([new_cube, cube], axis=1).min(axis=1)
    out = df.copy()
    out["Inbound_Cube"] = cube.where(~have, new_cube).to_numpy()
    info.update({
        "repriced_rows": int(have.sum()),
        "pe_before": float(cube.sum() / CUFT_PER_PE),
        "pe_after": float(out["Inbound_Cube"].sum() / CUFT_PER_PE),
    })
    return out, info


LAG_CURVE = (Path(__file__).resolve().parent.parent / "data" / ".gastank_v2_cache"
             / "wro_lag_curve.pkl")


def _load_lag_curve() -> "pd.Series | None":
    """Measured receiving lag: P(received on day k relative to the stated ETA).

    Built from 98,601 completed WROs over 12 months. The source column is
    `LastUpdate`, NOT a receipt timestamp — `ArrivedDate` is empty on all
    ~177,000 WROs and `ReceivingDate` has two rows, so the fields that should
    record receipt were never populated. It is therefore a PROXY, and a later
    edit to a WRO moves its timestamp.

    What argues it is usable anyway: the distribution peaks exactly on the ETA
    day (13,032 WROs, the single largest bucket) and decays monotonically either
    side — 23.5% by the ETA, 47.7% by +3d, 70.4% by +7d, 85.0% by +14d, 95.2% by
    +30d. A generic audit timestamp has no reason to mode on the expected
    arrival date; that shape is the receiving process showing through.

    Absent, the caller falls back to `snap` and says so. It is never
    reconstructed from an assumption — the whole point of phasing is that the
    shape is measured rather than chosen.
    """
    if not LAG_CURVE.exists():
        return None
    try:
        d = pd.read_pickle(LAG_CURVE).sort_values("lag_days")
        pmf = d.set_index("lag_days")["wros"].astype(float)
        total = pmf.sum()
        return pmf / total if total > 0 else None
    except Exception as exc:
        logger.warning("lag curve unreadable (%s)", exc)
        return None


def _phase_overdue(df: pd.DataFrame, overdue: pd.Series, today: pd.Timestamp,
                   pmf: "pd.Series") -> pd.DataFrame:
    """Re-date past-due rows across the months the curve says they will land in.

    For a WRO already D days overdue AND STILL OPEN, the remaining arrival
    distribution is the curve conditioned on `lag > D` — measured per row from
    its own age, with no spread parameter chosen by hand. A WRO three days late
    is mostly still arriving this week; one four months late has nearly
    exhausted the curve and is pushed out or effectively written off, without
    anyone picking a cutoff.

    Split at MONTH grain, since every consumer buckets by month
    (`aggregate_wro_by_month`); a daily split would multiply the book by several
    hundred for no gain. `Inbound_Units` and `Inbound_Cube` divide by weight;
    `Inbound_SKUs` is a COUNT, so it rides entirely on the largest fragment
    rather than being split into fractions of a SKU.
    """
    cdf = pmf.cumsum()
    days = pmf.index.to_numpy()
    rows, dropped = [], []
    for idx, row in df.loc[overdue].iterrows():
        age = int((today - row["Date"]).days)
        prior = cdf[cdf.index <= age]
        surv = 1.0 - (float(prior.iloc[-1]) if len(prior) else 0.0)
        future = days[days > age]
        if surv <= 1e-9 or len(future) == 0:
            dropped.append(idx)      # curve exhausted: treat as landing now
            continue
        w = pmf.loc[future].to_numpy() / surv
        when = today + pd.to_timedelta((future - age).astype(int), unit="D")
        bucket = pd.Series(w).groupby(pd.Series(when).dt.to_period("M").values).sum()
        first = True
        for per, weight in bucket.sort_values(ascending=False).items():
            if weight <= 1e-9:
                continue
            frag = row.copy()
            start = per.to_timestamp()
            frag["Date"] = max(start, today)
            for c in ("Inbound_Units", "Inbound_Cube"):
                if c in frag.index:
                    frag[c] = float(frag[c] or 0.0) * weight
            if not first and "Inbound_SKUs" in frag.index:
                frag["Inbound_SKUs"] = 0
            first = False
            rows.append(frag)
    keep = df.loc[~overdue]
    snapped = df.loc[dropped].copy()
    if len(snapped):
        snapped["Date"] = today
    parts = [keep, snapped] + ([pd.DataFrame(rows)] if rows else [])
    return pd.concat(parts, ignore_index=True)


def _apply_overdue_policy(df: pd.DataFrame, policy: str) -> tuple[pd.DataFrame, dict]:
    """Date past-due rows per `policy`. Returns (frame, what-it-did) for the log."""
    today = pd.Timestamp(datetime.today().date())
    overdue = df["Date"].notna() & (df["Date"] < today)
    info = {"policy": policy, "overdue_rows": int(overdue.sum()),
            "overdue_pe": float(df.loc[overdue, "Inbound_Cube"].sum() / CUFT_PER_PE),
            "dropped_rows": 0, "dropped_pe": 0.0}
    if not overdue.any():
        return df, info

    mode, _, arg = policy.partition(":")
    mode = mode.strip().lower() or "snap"

    if mode == "snap" and not arg:
        df.loc[overdue, "Date"] = today
        return df, info

    if mode == "snap":                       # snap:<days> — snap the young, drop the stale
        try:
            cutoff = float(arg)
        except ValueError:
            logger.warning("WRO_OVERDUE_POLICY %r: bad day count, using plain snap", policy)
            df.loc[overdue, "Date"] = today
            return df, info
        age = (today - df["Date"]).dt.days
        stale = overdue & (age >= cutoff)
        info["dropped_rows"] = int(stale.sum())
        info["dropped_pe"] = float(df.loc[stale, "Inbound_Cube"].sum() / CUFT_PER_PE)
        df.loc[overdue & ~stale, "Date"] = today
        return df.loc[~stale].copy(), info

    if mode == "phase":
        pmf = _load_lag_curve()
        if pmf is None:
            logger.warning("WRO_OVERDUE_POLICY=phase but no measured lag curve at %s "
                           "- falling back to snap rather than inventing a spread",
                           LAG_CURVE)
            df.loc[overdue, "Date"] = today
            info["policy"] = "snap (phase unavailable)"
            return df, info
        before = float(df["Inbound_Cube"].sum())
        out = _phase_overdue(df, overdue, today, pmf)
        after = float(out["Inbound_Cube"].sum())
        if abs(after - before) > max(1.0, before * 1e-6):
            logger.warning("phase: cube moved %.1f -> %.1f, falling back to snap",
                           before, after)
            df.loc[overdue, "Date"] = today
            info["policy"] = "snap (phase failed conservation)"
            return df, info
        info["phased_rows"] = int(overdue.sum())
        return out, info

    if mode == "drop":
        info["dropped_rows"] = int(overdue.sum())
        info["dropped_pe"] = info["overdue_pe"]
        return df.loc[~overdue].copy(), info

    if mode != "keep":
        logger.warning("WRO_OVERDUE_POLICY %r not recognised — using snap", policy)
        df.loc[overdue, "Date"] = today
    return df, info


def _from_pbi(path: Path, universe: pd.DataFrame | None) -> pd.DataFrame:
    """Reshape the Power BI book into the `inbound_wro` schema.

    `Inbound_Cube` is Est Pallets x 60 — a PE count converted to cube, so every consumer that
    divides by CUFT_PER_PE recovers the model's own pallet figure exactly. Nothing is
    back-derived from dims, which is the entire point.
    """
    ex = pd.read_excel(path)
    ex = ex[ex["WRO ID"].notna() & ex["User ID"].notna()].copy()   # drops Total / filter rows

    eta = pd.to_datetime(ex.get("ETA/Appt"), errors="coerce")
    site = ex["Final Destination"].astype(str).str.strip()
    fcmap = _site_fc_map(universe)

    out = pd.DataFrame({
        "Date": eta,
        "SiteName": site,
        "FulfillmentCenterId": site.map(fcmap).astype("Int64"),
        "UserId": pd.to_numeric(ex["User ID"], errors="coerce").astype("Int64"),
        "Inbound_SKUs": pd.to_numeric(ex.get("Distinct SKUs"), errors="coerce").fillna(0.0),
        "Inbound_Units": pd.to_numeric(ex["Units"], errors="coerce").fillna(0.0),
        "Inbound_Cube": pd.to_numeric(ex["Est Pallets"], errors="coerce").fillna(0.0) * CUFT_PER_PE,
        # Carried for provenance and for anything that wants WRO identity. No consumer needs
        # these, and the sheet path leaves them absent, so nothing may depend on them.
        "WroId": pd.to_numeric(ex["WRO ID"], errors="coerce").astype("Int64"),
        "NewSKUs": pd.to_numeric(ex.get("#New SKUs"), errors="coerce").fillna(0.0),
        "LoadType": ex.get("LoadType", pd.Series(index=ex.index, dtype=object)),
        "ETA_original": pd.to_datetime(ex.get("ETA"), errors="coerce"),
    })
    # A row with no units commits nothing. A row with no destination at all cannot be
    # attributed to a site by any source — the model itself carries a few (3 rows / 5 PE on
    # the 2026-11-02 book, all one merchant) — and a NaN SiteName would poison every groupby
    # downstream, so they are dropped here and counted in the log rather than left to spread.
    out = out[(out["Inbound_Units"] > 0) & out["SiteName"].notna()
              & (out["SiteName"].str.lower() != "nan")]
    return out.reset_index(drop=True)


def load_wro_book(
    *,
    universe: pd.DataFrame | None = None,
    source: str | None = None,
    overdue: str | None = None,
) -> tuple[pd.DataFrame, dict]:
    """The open-WRO book, in `inbound_wro` schema, from the best available source.

    Returns (frame, meta). `meta` carries what was read and what the dating policy did, so
    every build logs its own provenance instead of leaving it to be inferred from totals.

    `source`: "auto" (default — Power BI if present and fresh, else the sheet), "pbi" (refuse
    to fall back; raises if unavailable, for a run that must not silently use dims cube), or
    "sheet". Overridable from the environment with WRO_BOOK_SOURCE.
    """
    source = (source or os.environ.get("WRO_BOOK_SOURCE") or "auto").strip().lower()
    overdue = overdue or os.environ.get("WRO_OVERDUE_POLICY") or "snap"
    meta: dict = {"source": None, "path": None, "age_hours": None}

    df = None
    if source in ("auto", "pbi"):
        path = _pbi_path()
        if path is None:
            if source == "pbi":
                raise FileNotFoundError(
                    "WRO_BOOK_SOURCE=pbi but no Power BI export found. Run "
                    "`python pbi_client.py --export` in storage_optimizer, or set WRO_PBI_PATH.")
            logger.warning("WRO book: no Power BI export found — using the inbound_wro sheet "
                           "(dims-derived cube). Run storage_optimizer/pbi_client.py --export.")
        else:
            age_h = (datetime.now().timestamp() - path.stat().st_mtime) / 3600.0
            if age_h > MAX_AGE_DAYS * 24 and source != "pbi":
                logger.warning(
                    "WRO book: %s is %.1f days old (limit %.0f) — falling back to the "
                    "inbound_wro sheet, which the chain rebuilds every run. Refresh it with "
                    "storage_optimizer/pbi_client.py --export.",
                    path.name, age_h / 24, MAX_AGE_DAYS)
            else:
                df = _from_pbi(path, universe)
                meta.update(source="powerbi", path=str(path), age_hours=round(age_h, 1))

    if df is None:
        df = pd.read_excel(EXCEL_FILE, sheet_name="inbound_wro", engine="openpyxl")
        meta.update(source="sheet", path=str(EXCEL_FILE),
                    age_hours=round((datetime.now().timestamp()
                                     - EXCEL_FILE.stat().st_mtime) / 3600.0, 1))

    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df["Inbound_Cube"] = pd.to_numeric(df["Inbound_Cube"], errors="coerce").fillna(0.0)

    unmapped = int(df["FulfillmentCenterId"].isna().sum())
    # Re-price per SKU BEFORE dating: phasing splits rows, and cube must be
    # right on a whole row before any of it is divided across months.
    if CUBE_BASIS in ("sku", "sku_min"):
        df, basis = _apply_sku_cube(df)
    else:
        basis = {"basis": "merchant"}
    df, dated = _apply_overdue_policy(df, overdue)
    meta.update(basis)
    meta.update(dated, rows=len(df), unmapped_fc=unmapped,
                units=float(df["Inbound_Units"].sum()),
                pe=float(df["Inbound_Cube"].sum() / CUFT_PER_PE))
    return df, meta


def log_wro_book(meta: dict, *, prefix: str = "WRO book") -> None:
    """One line of provenance, printed the same way by every consumer."""
    basis = "Est Pallets (Power BI)" if meta["source"] == "powerbi" else "dims cube (inbound_wro.sql)"
    msg = (f"{prefix}: {meta['source']} — {basis}; {meta['rows']:,} rows, "
           f"{meta['units']:,.0f} units, {meta['pe']:,.0f} PE; "
           f"age {meta['age_hours']:.1f}h; overdue policy '{meta['policy']}' "
           f"({meta['overdue_rows']:,} rows / {meta['overdue_pe']:,.0f} PE past due")
    if meta["dropped_rows"]:
        msg += f", {meta['dropped_rows']:,} rows / {meta['dropped_pe']:,.0f} PE dropped"
    msg += ")"
    if meta.get("unmapped_fc"):
        msg += f"  [{meta['unmapped_fc']:,} rows with no FC id]"
    print(msg, flush=True)
