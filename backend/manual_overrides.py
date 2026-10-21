"""Manual per-merchant overrides applied at NORMALIZATION time (not in the
projection engine — engine logic stays untouched by design).

MANUAL_FLAT_UIDS: merchants the capacity team has reviewed and directed to be
held FLAT at their current ("Now") position across the whole horizon — used
when the model's organic projection for a specific client is not credible and
the generic guardrails (floor / 12% cap) don't bind. The flatten is anchored
to each build's own Now row, never to hardcoded values (lesson from the
retired normalize_amos_pe.py: hardcoded anchors drift).

Applied by build_normalized_canonical.py (dashboard source) and
normalize_over_projected.py (dated fully_normalized + exports). Flagged rows
get a `manual_flat` column for auditability.
"""
from __future__ import annotations

import pandas as pd

# UserId -> reason (kept short; date + who asked)
MANUAL_FLAT_UIDS: dict[int, str] = {
    375247: "Clean Simple Eats — sustained in>>out wedge @ FTW-1; hold at Now (user directive 2026-07-13)",
    348942: "EHPLabs — inbound ~3x forecast outbound @ FTW-1; hold at Now (user directive 2026-07-13)",
}

# SITE-SCOPED flats: (UserId, SiteName) -> reason.
#
# Same treatment as MANUAL_FLAT_UIDS but confined to one site, because a
# merchant can be wrong at one FC and perfectly reasonable at the others —
# flattening the whole UserId to fix one site throws away good signal.
#
# Truvani (2026-10-21, user directive): "only 120 pallets of WRO incoming, the
# commitment is stale and not true". The ramp commitment was already dropped
# (RAMP_COMMITMENT_EXCLUDE_UIDS, 2026-10-12), but MDW-14 kept growing
# 1,307 -> 2,412 PE on `wro+wroactual` — the booked-WRO path, reading
# 1,494,502 units / 956 PE against the ~120 pallets actually inbound. That gap
# is the overdue-WRO snap: inbound_wro.sql pushes any open WRO past its
# ExpectedDateOfArrival onto the current week and only ages rows out on
# InsertDate (4 months), so a long-dead WRO still presents as arriving now.
# Both UserIds are listed because the business runs under two and their rows
# stack at this site. Their OTHER sites are deliberately untouched — the
# growth there is small (ATL-12 +70 PE, DFW-12 +30, ONT-10 +20) and not
# implicated.
#
# This is a targeted suppression, not the fix. The real fix is an age cut-off
# on overdue WROs, mirroring planning_v2's 60-day STUCK rule; until that lands
# this keeps one known-bad site out of the delivered numbers.
MANUAL_FLAT_PAIRS: dict[tuple[int, str], str] = {
    (397632, "MDW-14 Bolingbrook 5 (IL)"):
        "Truvani — overdue-WRO snap inflates inbound ~8x vs ~120 pallets real "
        "(user directive 2026-10-21)",
    (421152, "MDW-14 Bolingbrook 5 (IL)"):
        "Truvani second UserId at the same site — same cause, rows stack",

    # Saatva (2026-10-21, user directive: "Saatva is duplicated in MDW-10").
    # ONE commitment captured TWICE under two UserIds — 431973 carries a JIRA
    # ticket for 329 PE arriving 2026-10-22, 434024 a Salesforce opportunity
    # for 325 PE arriving 2026-10-30. Same merchant, same site, both
    # pipeline_only with zero current inventory, ~300 PE each: the engine has
    # no way to know they are one onboarding, so MDW-10 carried ~638 PE for a
    # ~325 PE commitment. Flattening the Salesforce twin to its Now row (zero)
    # removes the duplicate and leaves the JIRA one standing — JIRA Site
    # Access Requests are the operational commitment and it lands first. If
    # the merchant turns out to live under 434024 instead, swap which is
    # listed here.
    (434024, "MDW-10 Bolingbrook 3 (IL)"):
        "Saatva duplicate — same commitment as UserId 431973 (SF 325 PE vs "
        "JIRA 329 PE); keep the JIRA twin (user directive 2026-10-21)",

    # Poppy and Peonies (2026-10-21, user directive: "they are sending only
    # 100 PEs"). A 2,000-PE Salesforce Midwest commitment dated 2026-07-14 was
    # carrying MDW-10 from 906 to 1,849 PE, against 215 PE of actually booked
    # WRO at that site. Flat at Now holds them at their real current position.
    (421065, "MDW-10 Bolingbrook 3 (IL)"):
        "Poppy & Peonies — stale 2,000-PE SF commitment vs ~100-215 PE real "
        "inbound (user directive 2026-10-21)",
}

# Stock-level columns to pin at the Now value (whichever are present).
_STOCK_COLS = ["Vol Cuft", "PE", "Reach Locs",
               "N/A", "Bin", "Pallette", "Shelf", "HalfPallet", "DoublePallet",
               "RingBin", "ShoeShelf", "TallPallet", "BulkPallet",
               "DrawerBinS", "DrawerBinL"]


def flatten_flagged(mm: pd.DataFrame, snapshot_label: str = "Now") -> tuple[pd.DataFrame, int]:
    """Hold MANUAL_FLAT_UIDS merchants flat at their Now row (per site).

    For every future month of a flagged (SiteName, UserId): stock columns are
    set to that pair's Now values, In Units is set equal to Out Units (net
    flow zero — the drain story stays visible, replenishment matches it), and
    Δ/Net columns are zeroed. Returns (mm, flagged_row_count).
    """
    if mm.empty or "UserId" not in mm.columns:
        return mm, 0
    uids = set(MANUAL_FLAT_UIDS)
    _uid = pd.to_numeric(mm["UserId"], errors="coerce")
    mask = _uid.isin(uids)
    # Site-scoped flats (see MANUAL_FLAT_PAIRS) — a merchant can be wrong at
    # one site and fine at the others, and flattening all of them to fix one
    # would discard good signal.
    if MANUAL_FLAT_PAIRS and "SiteName" in mm.columns:
        _pair = pd.Series(list(zip(_uid.fillna(-1).astype("Int64"),
                                   mm["SiteName"].astype(str))), index=mm.index)
        mask = mask | _pair.isin(set(MANUAL_FLAT_PAIRS))
    if not mask.any():
        return mm, 0

    mm = mm.copy()
    mm["manual_flat"] = False
    stock = [c for c in _STOCK_COLS if c in mm.columns]
    dcols = [f"Δ {c}" for c in _STOCK_COLS if f"Δ {c}" in mm.columns]

    flagged = mm[mask]
    for (site, uid), grp in flagged.groupby(["SiteName", "UserId"], dropna=False):
        now = grp[grp["Month"] == snapshot_label]
        if now.empty:
            continue
        now_vals = now.iloc[0]
        fut_idx = grp.index[grp["Month"] != snapshot_label]
        for c in stock:
            mm.loc[fut_idx, c] = now_vals.get(c, 0)
        if {"In Units", "Out Units"} <= set(mm.columns):
            mm.loc[fut_idx, "In Units"] = mm.loc[fut_idx, "Out Units"]
        if "Net Units" in mm.columns:
            mm.loc[fut_idx, "Net Units"] = 0
        for dc in dcols:
            mm.loc[fut_idx, dc] = 0.0
        mm.loc[grp.index, "manual_flat"] = True
    return mm, int(mask.sum())
