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

def clean_universe(df: pd.DataFrame) -> pd.DataFrame:
    """
    Deduplicate universe (identical rows for same SiteName are an upstream
    data issue — safe to keep first occurrence).
    """
    df = df.drop_duplicates(subset="SiteName", keep="first").copy()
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
    # (UserId is intentionally dropped for site-level aggregation;
    #  the user-level path is handled by build_user_site_history.)

    # Reachable cube/units columns only exist when loading from live SQL.
    # Excel fallback won't have them — default to 0 so the groupby doesn't fail.
    if "Reachable_cube_stored" not in df.columns:
        df["Reachable_cube_stored"]  = 0.0
    if "Reachable_units_stored" not in df.columns:
        df["Reachable_units_stored"] = 0.0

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

    # Product Cube %: actual product volume vs mapped capacity (can exceed 100%)
    agg["product_cube_pct"] = (
        agg["Product_cube_stored"] / agg["Total_cube_capacity"].replace(0, np.nan) * 100
    ).round(2)

    # Loc Fill Rate: reachable locations used
    agg["loc_fill_pct"] = (
        agg["Occupied_reachable_locs"] / agg["Total_reachable_locs"].replace(0, np.nan) * 100
    ).round(2)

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
    merged = latest.merge(universe[available_cols], on="SiteName", how="left")
    # Ensure numeric and fill nulls for key fields
    merged["Total_Sq_ft"] = pd.to_numeric(merged.get("Total_Sq_ft", 0), errors="coerce").fillna(0)
    merged["SB_Sq_ft"]    = pd.to_numeric(merged.get("SB_Sq_ft", 0),    errors="coerce").fillna(0)
    # Launch date: FCI_LiveDate (universe) with fallback to min historical weekstart
    if "FCI_LiveDate" not in merged.columns:
        merged["FCI_LiveDate"] = pd.NaT
    if "min_weekstart" in latest.columns:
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
    ).round(2)
    agg["loc_fill_pct"] = (
        agg["occ_locs"] / agg["tot_locs"].replace(0, np.nan) * 100
    ).round(2)
    agg["product_cube_pct"] = (
        agg["occ_product"] / agg["tot_cube"].replace(0, np.nan) * 100
    ).round(2)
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
    agg["med_loc_cube_util"] = (agg["occ_cube"]    / agg["tot_cube"].replace(0, np.nan) * 100).round(1)
    agg["med_loc_fill"]      = (agg["occ_locs"]    / agg["tot_locs"].replace(0, np.nan) * 100).round(1)
    agg["med_product_cube"]  = (agg["occ_product"] / agg["tot_cube"].replace(0, np.nan) * 100).round(1)
    region = agg.drop(columns=["occ_cube","tot_cube","occ_locs","tot_locs","occ_product"])
    return region


# ─────────────────────────────────────────────────────────────────────────────
# USER × SITE × DATE — merchant-level breakdown (last 14 days only)
# ─────────────────────────────────────────────────────────────────────────────

def build_user_site_history(df: pd.DataFrame) -> pd.DataFrame:
    """
    Aggregate raw historical (with UserId) to one row per
    (date, SiteName, UserId) for the last 14 days.
    Used for merchant concentration and DoD delta views.
    """
    if "UserId" not in df.columns:
        return pd.DataFrame()

    # Only last 14 days (daily rows) — weekly/monthly rows have NULL UserId
    # because the location table doesn't carry UserId
    cutoff = pd.Timestamp.now().normalize() - pd.Timedelta(days=14)
    recent = df[df["weekstart"] >= cutoff].copy()
    if recent.empty:
        return pd.DataFrame()

    agg = recent.groupby(["weekstart", "SiteName", "regionname", "UserId"], as_index=False).agg(
        product_cube_stored =("product_cube",     "sum"),
        outside_map_cube    =("outside_map_cube", "sum"),
        dist_SKUs           =("dist_SKUs",        "sum"),
        units_stored        =("units_stored",      "sum"),
    )
    agg["weekstart"] = agg["weekstart"].dt.strftime("%Y-%m-%d")
    return agg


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