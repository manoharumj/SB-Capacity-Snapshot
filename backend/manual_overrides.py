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
    mask = pd.to_numeric(mm["UserId"], errors="coerce").isin(uids)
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
