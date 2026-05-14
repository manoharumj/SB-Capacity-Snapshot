"""
transform.py
────────────
All aggregation and metric computation logic lives here.
Mirrors exactly the pandas logic validated during the analysis phase.
Input:  raw DataFrames from SQL queries
Output: clean dicts ready to be returned as JSON by the API
"""

import numpy as np
import pandas as pd


# ─────────────────────────────────────────────────────────────────────────────
# UNIVERSE
# ─────────────────────────────────────────────────────────────────────────────

_EXCLUDE_FC_TYPES = {"Hub", "Long Term Storage"}

def clean_universe(df: pd.DataFrame) -> pd.DataFrame:
    """
    Deduplicate universe (identical rows for same SiteName are an upstream
    data issue — safe to keep first occurrence).
    """
    if "FulfillmentCenterTypeDesc" in df.columns:
        df = df[~df["FulfillmentCenterTypeDesc"].isin(_EXCLUDE_FC_TYPES)].copy()
    # Drop rows with null/blank SiteName — these are data-quality artifacts
    # from the live DB universe query (e.g. dim rows for non-FC entries) and
    # blow up downstream sort keys in slotting / region rollups in planning.
    df = df[df["SiteName"].notna()].copy()
    df = df[df["SiteName"].astype(str).str.strip() != ""].copy()
    df = df.drop_duplicates(subset="SiteName", keep="first").copy()
    if "Country" in df.columns:
        df["Country"] = df["Country"].astype(str).str.strip()
    df["FMS_LiveDate"] = pd.to_datetime(df["FMS_LiveDate"], format="mixed", errors="coerce").dt.strftime("%Y-%m-%d")
    if "FCI_LiveDate" in df.columns:
        df["FCI_LiveDate"] = pd.to_datetime(df["FCI_LiveDate"], format="mixed", errors="coerce").dt.strftime("%Y-%m-%d")
    # Strip commas from sq ft values like "279,552" before converting to numeric
    for col in ["Total_Sq_ft", "SB_Sq_ft"]:
        if col in df.columns:
            df[col] = (
                df[col].astype(str)
                    .str.replace(",", "", regex=False)
                    .str.strip()
            )
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
    return df


# ─────────────────────────────────────────────────────────────────────────────
# HISTORICAL — per-row derived fields
# ─────────────────────────────────────────────────────────────────────────────

def enrich_historical(df: pd.DataFrame) -> pd.DataFrame:
    """
    Add pre-aggregation derived columns to the raw historical DataFrame.
    Column names use the agreed mapping:
        Total_cube_capacity_occupied = All occupied WMS locations → cube
        Product_cube_stored          = Actual product volume in WMS
        CubeStoredOutsideMap         = Product outside mapped locations
        Packaging_mat_cube           = Packaging material volume
    """
    df = df.copy()
    df["weekstart"] = pd.to_datetime(df["weekstart"], errors="coerce")
    # Date granularity is handled in SQL:
    # pre-2026 = month start, 2026 to 14d ago = Sunday week start, last 14d = daily

    # Carry UserId and units_stored through if present
    if "UserId" in df.columns:
        df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
    if "units_stored" not in df.columns:
        df["units_stored"] = 0

    # Null-safe numeric fills for cube fields
    df["outside_map_cube"] = pd.to_numeric(df["CubeStoredOutsideMap"], errors="coerce").fillna(0)
    df["packaging_cube"]   = pd.to_numeric(df["Packaging_mat_cube"],  errors="coerce").fillna(0)
    df["product_cube"]     = pd.to_numeric(df["Product_cube_stored"],  errors="coerce").fillna(0)

    # Sellable = product stored minus packaging material
    df["sellable_cube"] = (df["product_cube"] - df["packaging_cube"]).clip(lower=0)

    # Total stored including outside-map
    df["total_stored_cube"] = df["product_cube"] + df["outside_map_cube"]

    return df


# ─────────────────────────────────────────────────────────────────────────────
# HISTORICAL — site × week aggregation
# ─────────────────────────────────────────────────────────────────────────────

def aggregate_site_week(df: pd.DataFrame) -> pd.DataFrame:
    """
    Collapse TypeId (and UserId when present) rows → one row per (period_start, SiteName).
    Date granularity from SQL:
      - pre-2026:        month start
      - 2026 to 14d ago: Sunday week start
      - last 14 days:    raw daily dates
    Capacity fields are summed across zones; ratios recomputed after summing.
    """
    # Single copy up front — avoids repeated full-DataFrame duplication when
    # adding missing columns below (previously copied up to 3 times).
    df = df.copy()

    group_keys = ["weekstart", "SiteName", "regionname"]
    # UserId is intentionally dropped for site-level aggregation;
    # per-merchant grain comes from user_breakdown.sql, which is loaded
    # straight into payload["user_site_history"] via to_records (no transform).

    # Reachable cube/units columns only exist when loading from live SQL.
    # Excel fallback won't have them — default to 0 so the groupby doesn't fail.
    if "Reachable_cube_stored" not in df.columns:
        df["Reachable_cube_stored"]  = 0.0
    if "Reachable_units_stored" not in df.columns:
        df["Reachable_units_stored"] = 0.0

    # SiteStatus: "Active Sites" or "Closed Sites" from historical SQL.
    # Carry it forward by taking the LAST value per site-week group (matches the
    # most recent DB snapshot status for that period).  Falls back to "Unknown"
    # if the column is absent (old Excel without this field).
    has_status = "SiteStatus" in df.columns
    if not has_status:
        df["SiteStatus"] = "Unknown"

    agg = df.groupby(group_keys, as_index=False).agg(
        Total_cube_capacity     =("Total_cube_capacity",              "sum"),
        Occ_loc_cube            =("Total_cube_capacity_occupied",     "sum"),
        Product_cube_stored     =("product_cube",                     "sum"),
        Outside_map_cube        =("outside_map_cube",                 "sum"),
        Packaging_cube          =("packaging_cube",                   "sum"),
        Sellable_product_cube   =("sellable_cube",                    "sum"),
        Total_reachable_locs    =("Total_reachable_locs",             "sum"),
        Occupied_reachable_locs =("Occupied_reachable_locs",          "sum"),
        Created_locs            =("CreatedLocations",                 "sum"),
        Occupied_locs_total     =("OccupiedLocations",                "sum"),
        dist_SKUs_sum           =("dist_SKUs",                        "sum"),
        TypeId_count            =("TypeId",                           "nunique"),
        Reachable_cube_stored   =("Reachable_cube_stored",            "sum"),
        Reachable_units_stored  =("Reachable_units_stored",           "sum"),
        units_stored            =("units_stored",                     "sum"),
        SiteStatus              =("SiteStatus",                       "last"),
    )

    # Min historical date per site — used as launch date fallback
    min_dates = df.groupby("SiteName")["weekstart"].min().reset_index()
    min_dates.columns = ["SiteName", "min_weekstart"]
    min_dates["min_weekstart"] = min_dates["min_weekstart"].dt.strftime("%Y-%m-%d")
    agg = agg.merge(min_dates, on="SiteName", how="left")

    # ── Primary utilisation metrics ───────────────────────────────────────
    # Loc Cube Util: WMS location occupancy (bounded ≤ 100% by definition)
    agg["loc_cube_util_pct"] = (
        agg["Occ_loc_cube"] / agg["Total_cube_capacity"].replace(0, np.nan) * 100
    ).round(2)

    # Capped at 100% — has_outside_map already signals overfill.
    agg["product_cube_pct"] = (
        agg["Product_cube_stored"] / agg["Total_cube_capacity"].replace(0, np.nan) * 100
    ).clip(upper=100).round(2)

    agg["loc_fill_pct"] = (
        agg["Occupied_reachable_locs"] / agg["Total_reachable_locs"].replace(0, np.nan) * 100
    ).clip(upper=100).round(2)

    # ── IsReachable-based cube-per-unit ratios ────────────────────────────
    # reachable_cube_per_unit: avg cube per unit in IsReachable=1 locations
    # Used by the JS forecast to convert unit forecasts → cube fill rate pressure
    agg["reachable_cube_per_unit"] = np.where(
        agg["Reachable_units_stored"] > 0,
        (agg["Reachable_cube_stored"] / agg["Reachable_units_stored"]).round(4),
        np.nan
    )
    # nonreachable: complement — cube and units in non-reachable locations
    nonreach_cube  = (agg["Product_cube_stored"] - agg["Reachable_cube_stored"]).clip(lower=0)
    nonreach_units = (agg["units_stored"] - agg["Reachable_units_stored"]).clip(lower=0)
    agg["nonreachable_cube_per_unit"] = np.where(
        nonreach_units > 0,
        (nonreach_cube / nonreach_units).round(4),
        np.nan
    )

    # Outside-map flag
    agg["has_outside_map"] = agg["Outside_map_cube"] > 0

    # ── Pallet Equivalence (PE) metrics ───────────────────────────────────
    # PE_capacity: from DIM_PackageType.PEConversionFactor (historical.sql adds
    # Total_PE_capacity = SUM(LocationCount × PEConversionFactor)).
    # Fallback to /60 for rows loaded from older Excel cache without that column.
    if "Total_PE_capacity" in df.columns:
        pe_cap_src = df.groupby(group_keys, as_index=False).agg(
            Total_PE_capacity=("Total_PE_capacity", "sum")
        )
        agg = agg.merge(pe_cap_src, on=group_keys, how="left")
        agg["PE_capacity"] = pd.to_numeric(agg["Total_PE_capacity"], errors="coerce").fillna(
            agg["Total_cube_capacity"] / 60.0
        ).round(1)
        agg = agg.drop(columns=["Total_PE_capacity"])
    else:
        # Excel fallback: no PEConversionFactor column, use cube / 60
        agg["PE_capacity"] = (agg["Total_cube_capacity"] / 60.0).round(1)
    agg["PE_stored"]   = (agg["Product_cube_stored"] / 60.0).round(1)
    agg["PE_util_pct"] = (
        agg["Product_cube_stored"] / agg["Total_cube_capacity"].replace(0, np.nan) * 100
    ).round(2)  # same as loc_cube_util_pct but useful for PE-lens views

    agg["weekstart"] = agg["weekstart"].dt.strftime("%Y-%m-%d")
    return agg


# ─────────────────────────────────────────────────────────────────────────────
# LATEST SNAPSHOT — one row per site
# ─────────────────────────────────────────────────────────────────────────────

def latest_snapshot(site_week: pd.DataFrame) -> pd.DataFrame:
    """
    Return the most recent row per site that has actual occupancy data
    (loc_cube_util_pct is not null/zero-from-null).

    Problem: the historical SQL can produce a row for today with
    Total_cube_capacity populated (from #created) but all occupancy
    columns NULL (Fact_InventoryDailySnapshot only has rows for < GETDATE()).
    Using .last() blindly picks that hollow today-row → every metric shows 0%.

    Fix: per site, prefer the latest row where Occ_loc_cube > 0 or
    loc_cube_util_pct is not null.  Fall back to absolute last only when
    no row has occupancy data (brand-new/empty site).
    """
    sw = site_week.sort_values("weekstart").copy()

    # Rows that have real occupancy data
    has_occ = sw["Occ_loc_cube"].notna() & (sw["Occ_loc_cube"] > 0)
    sw_with_data = sw[has_occ]

    if sw_with_data.empty:
        # No site has any occupancy — fall back to plain last
        return sw.groupby("SiteName", as_index=False).last()

    # For sites that have at least one occupied row: latest occupied row
    latest_occ = (
        sw_with_data
        .groupby("SiteName", as_index=False)
        .last()
    )

    # For sites with zero occupied rows (new/empty): absolute last row
    sites_with_data = set(latest_occ["SiteName"])
    sw_no_data = sw[~sw["SiteName"].isin(sites_with_data)]
    if not sw_no_data.empty:
        latest_no_data = sw_no_data.groupby("SiteName", as_index=False).last()
        latest_occ = pd.concat([latest_occ, latest_no_data], ignore_index=True)

    return latest_occ


# ─────────────────────────────────────────────────────────────────────────────
# MERGE universe onto latest snapshot
# ─────────────────────────────────────────────────────────────────────────────

UNIVERSE_COLS = [
    # regionname already comes from historical — exclude to avoid _x/_y collision
    "SiteName", "FulfillmentCenterId",          # FulfillmentCenterId is the join key to unit_forecast
    "FMS_LiveDate", "FCI_LiveDate", "Total_Sq_ft", "SB_Sq_ft",
    "FulfillmentCenterTypeDesc", "Country", "SC_status", "Hub",
    "WC_TempControl_flag", "WC_DG_flag", "WC_Haz_flag",
    "WC_Class2_flag", "WC_Class3_flag", "WC_Class4_9_flag",
    "WC_B2B_flag", "GMP_GFSI_flag",
    "CloseOrContractEndDate",
]

def merge_universe(latest: pd.DataFrame, universe: pd.DataFrame) -> pd.DataFrame:
    available_cols = [c for c in UNIVERSE_COLS if c in universe.columns]
    # Universe-first LEFT JOIN so brand-new sites with no historical snapshots still appear.
    # regionname lives in universe (as "regionname" after normalise_columns) but is excluded
    # from UNIVERSE_COLS to avoid _x/_y collisions with historical rows that also carry it.
    # Handle it explicitly: bring it from universe, then coalesce with historical regionname.
    uni_cols = available_cols.copy()
    has_uni_region = "regionname" in universe.columns and "regionname" not in uni_cols
    if has_uni_region:
        uni_cols = uni_cols + ["regionname"]
    merged = universe[uni_cols].merge(latest, on="SiteName", how="left", suffixes=("_uni", ""))
    # Coalesce: prefer historical regionname (from latest), fall back to universe regionname
    if has_uni_region and "regionname_uni" in merged.columns:
        merged["regionname"] = merged["regionname"].fillna(merged["regionname_uni"])
        merged = merged.drop(columns=["regionname_uni"])
    # Debug: log any universe sites missing from merged (should not happen with LEFT join)
    import logging as _log
    _logger = _log.getLogger(__name__)
    _logger.info("merge_universe: universe=%d rows, latest=%d rows, merged=%d rows", len(universe), len(latest), len(merged))
    _mdw = merged[merged["SiteName"].str.contains("MDW-13", na=False)]
    if not _mdw.empty:
        row = _mdw.iloc[0]
        _logger.info("MDW-13 found in merged: regionname=%s, loc_cube_util_pct=%s, Total_cube_capacity=%s",
                     row.get("regionname"), row.get("loc_cube_util_pct"), row.get("Total_cube_capacity"))
    else:
        _logger.warning("MDW-13 NOT in merged — checking universe: %s",
                        universe[universe["SiteName"].str.contains("MDW-13", na=False)][["SiteName"]].to_dict())
    # Ensure numeric and fill nulls for key fields
    merged["Total_Sq_ft"] = pd.to_numeric(merged.get("Total_Sq_ft", 0), errors="coerce").fillna(0)
    merged["SB_Sq_ft"]    = pd.to_numeric(merged.get("SB_Sq_ft", 0),    errors="coerce").fillna(0)
    # Ensure metric columns exist for sites with no history (show as 0 / null)
    for col in ["Occ_loc_cube", "Total_cube_capacity", "loc_cube_util_pct",
                "Occupied_reachable_locs", "Total_reachable_locs", "loc_fill_pct",
                "Product_cube_stored", "product_cube_pct"]:
        if col not in merged.columns:
            merged[col] = np.nan
    # Launch date: FCI_LiveDate (universe) with fallback to min historical weekstart
    if "FCI_LiveDate" not in merged.columns:
        merged["FCI_LiveDate"] = pd.NaT
    if "min_weekstart" in merged.columns:
        merged["launch_date"] = merged["FCI_LiveDate"].fillna(merged["min_weekstart"])
    else:
        merged["launch_date"] = merged["FCI_LiveDate"]
    return merged


# ─────────────────────────────────────────────────────────────────────────────
# TREND — regional medians by week
# ─────────────────────────────────────────────────────────────────────────────

def build_trend(site_week: pd.DataFrame) -> pd.DataFrame:
    # Weighted network average: sum(occupied) / sum(total) per region per week
    agg = site_week.groupby(["weekstart", "regionname"], as_index=False).agg(
        sites             =("SiteName",                  "nunique"),
        occ_cube          =("Occ_loc_cube",               "sum"),
        tot_cube          =("Total_cube_capacity",         "sum"),
        occ_locs          =("Occupied_reachable_locs",     "sum"),
        tot_locs          =("Total_reachable_locs",        "sum"),
        occ_product       =("Product_cube_stored",         "sum"),
        outside_map_sites =("has_outside_map",             "sum"),
    )
    agg["loc_cube_util_pct"] = (
        agg["occ_cube"] / agg["tot_cube"].replace(0, np.nan) * 100
    ).clip(upper=100).round(2)
    agg["loc_fill_pct"] = (
        agg["occ_locs"] / agg["tot_locs"].replace(0, np.nan) * 100
    ).clip(upper=100).round(2)
    agg["product_cube_pct"] = (
        agg["occ_product"] / agg["tot_cube"].replace(0, np.nan) * 100
    ).clip(upper=100).round(2)
    trend = agg.drop(columns=["occ_cube","tot_cube","occ_locs","tot_locs","occ_product"])
    return trend


# ─────────────────────────────────────────────────────────────────────────────
# REGION SUMMARY
# ─────────────────────────────────────────────────────────────────────────────

def build_region_summary(merged: pd.DataFrame) -> pd.DataFrame:
    agg = merged.groupby("regionname", as_index=False).agg(
        sites             =("SiteName",                "count"),
        occ_cube          =("Occ_loc_cube",             "sum"),
        tot_cube          =("Total_cube_capacity",       "sum"),
        occ_locs          =("Occupied_reachable_locs",   "sum"),
        tot_locs          =("Total_reachable_locs",      "sum"),
        occ_product       =("Product_cube_stored",       "sum"),
        total_sqft        =("Total_Sq_ft",               "sum"),
        outside_map_sites =("has_outside_map",           "sum"),
    )
    agg["med_loc_cube_util"] = (agg["occ_cube"]    / agg["tot_cube"].replace(0, np.nan) * 100).clip(upper=100).round(1)
    agg["med_loc_fill"]      = (agg["occ_locs"]    / agg["tot_locs"].replace(0, np.nan) * 100).clip(upper=100).round(1)
    agg["med_product_cube"]  = (agg["occ_product"] / agg["tot_cube"].replace(0, np.nan) * 100).clip(upper=100).round(1)
    region = agg.drop(columns=["occ_cube","tot_cube","occ_locs","tot_locs","occ_product"])
    return region


# ─────────────────────────────────────────────────────────────────────────────
# SERIALISE — pandas → JSON-safe list of dicts
# ─────────────────────────────────────────────────────────────────────────────

def to_records(df: pd.DataFrame) -> list[dict]:
    """
    Converts a DataFrame to a list of dicts, safely handling numpy types,
    NaN, and inf values so FastAPI can serialise them without errors.
    """
    # Replace inf/-inf with NaN first, then NaN → None below
    df = df.replace([np.inf, -np.inf], np.nan)
    records = []
    for row in df.to_dict(orient="records"):
        clean = {}
        for k, v in row.items():
            if isinstance(v, float) and (np.isnan(v) or np.isinf(v)):
                clean[k] = None
            elif isinstance(v, np.integer):
                clean[k] = int(v)
            elif isinstance(v, np.floating):
                clean[k] = None if (np.isnan(v) or np.isinf(v)) else float(v)
            elif isinstance(v, np.bool_):
                clean[k] = bool(v)
            else:
                clean[k] = v
        records.append(clean)
    return records