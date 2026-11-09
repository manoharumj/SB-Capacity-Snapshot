"""Booked-WRO commitment floor for the 12% MoM over-projection cap.

WHY THIS EXISTS (2026-10-07, user directive — Eight Sleep / LAX-1).

`normalize_over_projected.py` and `build_normalized_canonical.py` both apply a
generic 12%/month growth cap to merchants whose forward projection outruns
their current position. The cap's job is to throttle UNVERIFIED organic trend
extrapolation, and it already exempts two populations whose growth is sourced
rather than guessed:

  * MerchForecast pins          (merchant handed us their own plan)
  * active NEW_LITE_PIPELINE_RAMP rows  (signed SF/JIRA commitment — 2026-09-07,
    the Truvani/MDW-14 case, where a verified 6,001-PE commitment was being
    throttled to 630 PE)

It did NOT exempt a booked WRO — which is strictly MORE observed than either of
those. A WRO is physical inventory with a date on it, already scheduled into a
building. Eight Sleep at LAX-1 had 16 open WROs carrying 123,301 units / 908 PE
(715 PE landing Oct 2026, 193 PE Nov), against a 688-PE current position. The
cap held them to 688 x 1.12^n — 771 PE in October — so October showed 36,284
inbound units against 89,377 actually booked, and the merchant did not reach
its committed level until Apr/May 2027. The peak was roughly right; the PHASING
was ~6 months late.

WHAT THIS DOES — a floor, not an exemption. Exempting the row outright would
let the organic trend run unchecked for the whole horizon, which is exactly
what the cap exists to stop (see the AMOS rows, where the cap is load-bearing
against corrupted dims). Instead the cap may not throttle a month BELOW what is
already booked to be in the building by then:

    allowed[m] = min( raw_model[m],  max( cap_ladder[m],  now + cum_wro[m] ) )

The `min(raw_model[m], ...)` is the important half: this can only ever RELEASE
the cap up to the model's own projection — it never invents growth the model
did not already forecast, and it never raises a row above its uncapped value.
Months past the end of the booked WROs fall back to the ordinary ladder, so a
merchant gets credit for what is scheduled and is capped on everything after.

Outbound is deliberately NOT subtracted from the floor. The floor is a
ceiling-raiser bounded by `raw_model[m]`, and the raw model already nets
outbound, so subtracting here would double-count it.

Only OPEN WROs are counted. `inbound_wro` is a full-replace open-orders
snapshot (not a key-merge — see CLAUDE.md "Large-sheet pickle sidecars"), so
nothing in it has been received yet and none of it is already inside `Now`.

DIMS-SUSPECT ROWS GET NO FLOOR — *WHEN THE BOOK IS DIMS-DERIVED*. The floor used
to be derived from `Inbound_Cube` as `queries/inbound_wro.sql` computes it, which
is the SAME cube quantity that is corrupted for merchants with inflated item
dims — so applying it to those rows was circular: bad cube justifying release of
the cap that exists to contain bad cube. Measured on the 2026-10-05 data before
the exclusion was added, the floor handed AMOS SWEETS +1,751 PE of peak at
ONT-11 and +1,015 at ABE-5, which is exactly backwards: the cap is load-bearing
there. `data_quality.py` already states the rule — "when dims_suspect, prefer
PE / type-loc-based cube over VolumeStored-derived numbers".

THE EXCLUSION LIFTS AUTOMATICALLY ON THE POWER BI BASIS (2026-11-02). `wro_book`
now prefers the IB Forecast model's `Est Pallets`, which counts pallet positions
from each SKU's recorded pallet pack and never touches item dims. The
circularity argument is specific to dims-derived cube, so on that basis it does
not apply and the exclusion would be throwing away a sound floor: 17 flagged
pairs carry 2,478 PE of booked-but-unfloored WRO on the 2026-11-02 book, led by
LTN-1 uid=412550 (869 PE) and MDW-11 uid=415285 (690 PE). The other floor input,
`now_pe`, comes from the PE pivot (location counts), so with a pallet-pack book
no part of the floor is dims-derived.

`floor_exclusions()` makes that decision ONCE and both cap implementations call
it, rather than each deciding for itself — the 2026-09-08 ramp exemption had to
be written twice because they diverge otherwise.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from backend.pe_factors import CUFT_PER_PE

DATA = Path(__file__).resolve().parent.parent / "data"
EXCEL_FILE = DATA / "fallback.xlsx"


def dims_suspect_pairs(export: pd.DataFrame | None) -> set[tuple[str, int]]:
    """(SiteName, UserId) pairs whose cube is untrustworthy — no WRO floor.

    Same rule and same constants as `data_quality.add_dims_flags`, just without
    its printing, because the cap runs before that function is called. Importing
    the thresholds keeps one definition of "suspect".
    """
    from backend.data_quality import DIMS_SUSPECT_RATIO, dims_ratio_series

    if export is None or export.empty:
        return set()
    if not {"SiteName", "UserId", "VolumeStored"} <= set(export.columns):
        return set()

    # Shared definition — do NOT recompute the ratio here. This function and
    # add_dims_flags once each had their own copy and silently disagreed once
    # the site-aware BulkPallet ceiling landed in only one of them; see
    # data_quality.dims_ratio_series for the AMOS @ ABE-5 case that caused.
    ratio = dims_ratio_series(export)
    hit = export.loc[ratio >= DIMS_SUSPECT_RATIO, ["SiteName", "UserId"]]

    out: set[tuple[str, int]] = set()
    for site, uid in zip(hit["SiteName"], hit["UserId"]):
        try:
            out.add((str(site), int(uid)))
        except (TypeError, ValueError):
            continue          # NaN-uid pipeline rows carry no booked WRO anyway
    return out


def _book(source: pd.DataFrame | None) -> tuple[pd.DataFrame | None, str]:
    """The open-WRO frame and the basis its cube is on ("pallets" or "dims").

    A frame handed in by a caller is used as given and assumed to be whatever that caller
    loaded; only the default path knows which source it read.
    """
    if source is not None:
        return source, "caller"
    try:
        from backend.wro_book import load_wro_book
        df, meta = load_wro_book()
        return df, ("pallets" if meta["source"] == "powerbi" else "dims")
    except Exception:
        pass
    try:
        return pd.read_excel(EXCEL_FILE, sheet_name="inbound_wro"), "dims"
    except Exception:
        return None, "dims"


def floor_exclusions(export: pd.DataFrame | None) -> set[tuple[str, int]]:
    """(SiteName, UserId) pairs the WRO floor must skip, given the book actually in use.

    Dims-suspect rows are excluded only while the book's cube is dims-derived. On the Power
    BI pallet-pack basis nothing about the floor comes from item dims, so the exclusion is
    dropped — see the module docstring. Both cap implementations call this; neither decides.
    """
    _, basis = _book(None)
    if basis == "pallets":
        return set()
    return dims_suspect_pairs(export)


def booked_wro_pe_by_month(
    months: list[str],
    *,
    source: pd.DataFrame | None = None,
    exclude_pairs: set[tuple[str, int]] | None = None,
) -> dict[tuple[str, int], dict[str, float]]:
    """(SiteName, UserId) -> {month_label: CUMULATIVE booked WRO PE through it}.

    `months` is the chain's month axis including the leading "Now" (as
    `gastank_window.month_labels()` returns it); "Now" is skipped, since open
    WROs have not landed yet and the current position already stands alone.

    Month labels are matched on the same "%b %Y" format the gastank window
    uses, so a WRO dated outside the window — including the 9999-12-31 sentinel
    rows that carry no real date — simply never matches and is ignored.
    """
    df, _ = _book(source)
    if df is None:
        return {}

    need = {"Date", "SiteName", "UserId", "Inbound_Cube"}
    if df is None or df.empty or not need <= set(df.columns):
        return {}

    df = df.loc[:, ["Date", "SiteName", "UserId", "Inbound_Cube"]].copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce")
    df["Inbound_Cube"] = pd.to_numeric(df["Inbound_Cube"], errors="coerce")
    df = df.dropna(subset=["Date", "SiteName", "UserId", "Inbound_Cube"])
    df = df[df["Inbound_Cube"] > 0]
    if df.empty:
        return {}

    forward = [m for m in months if m != "Now"]
    if not forward:
        return {}
    wanted = set(forward)

    df["_m"] = df["Date"].dt.strftime("%b %Y")
    df = df[df["_m"].isin(wanted)]
    if df.empty:
        return {}

    df["_pe"] = df["Inbound_Cube"] / CUFT_PER_PE
    g = df.groupby(["SiteName", "UserId", "_m"], as_index=False)["_pe"].sum()

    skip = exclude_pairs or set()
    out: dict[tuple[str, int], dict[str, float]] = {}
    for (site, uid), part in g.groupby(["SiteName", "UserId"], sort=False):
        if (str(site), int(uid)) in skip:
            continue                       # dims-suspect: cube can't justify a floor
        per_month = dict(zip(part["_m"], part["_pe"]))
        running = 0.0
        cum: dict[str, float] = {}
        for m in forward:                     # chain order, so cumulative is correct
            running += float(per_month.get(m, 0.0))
            cum[m] = running
        out[(str(site), int(uid))] = cum
    return out


def booked_wro_units_by_month(
    months: list[str],
    *,
    source: pd.DataFrame | None = None,
) -> dict[tuple[str, int], dict[str, float]]:
    """(SiteName, UserId) -> {month_label: booked WRO UNITS in that month}.

    Per-month, NOT cumulative, and in units rather than PE — this exists to
    protect `In Units` from being scaled below what is physically booked.

    WHY (2026-10-20, user directive). The engine gives booked WROs priority
    over its demand clamps (WRO_ACTUALS_PRIORITY), but
    normalize_over_projected's 12% cap then multiplies EVERY column in
    SCALE_BASE — which includes "In Units" — by the cap factor. So inbound the
    engine had just pinned to a real booking was being scaled away downstream,
    while the row kept its `+wroactual` label and still claimed the WRO had
    won. Measured on the 2026-10-20 build: `wro+wroactual` rows projected
    17.86M units against 18.19M booked, with individual rows far worse (Oasis
    @ ABE-4 Nov 49,065 vs 114,880 booked; ZIMA Dental @ ABE-1 Dec 173,616 vs
    271,256). All three worst offenders were cap-flagged at exactly those
    sites.

    Deliberately NOT cumulative: the cap scales a single month's row, so the
    restoration has to be month-matched. Cumulative would let an earlier
    month's booking prop up a later one.
    """
    df, _ = _book(source)
    if df is None:
        return {}

    need = {"Date", "SiteName", "UserId", "Inbound_Units"}
    if df is None or df.empty or not need <= set(df.columns):
        return {}

    df = df.loc[:, ["Date", "SiteName", "UserId", "Inbound_Units"]].copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce")
    df["Inbound_Units"] = pd.to_numeric(df["Inbound_Units"], errors="coerce")
    df = df.dropna(subset=["Date", "SiteName", "UserId", "Inbound_Units"])
    df = df[df["Inbound_Units"] > 0]
    if df.empty:
        return {}

    wanted = {m for m in months if m != "Now"}
    df["_m"] = df["Date"].dt.strftime("%b %Y")
    df = df[df["_m"].isin(wanted)]
    if df.empty:
        return {}

    g = df.groupby(["SiteName", "UserId", "_m"], as_index=False)["Inbound_Units"].sum()
    out: dict[tuple[str, int], dict[str, float]] = {}
    for (site, uid), part in g.groupby(["SiteName", "UserId"], sort=False):
        out[(str(site), int(uid))] = dict(zip(part["_m"], part["Inbound_Units"]))
    return out


def wro_floor(
    cum_by_month: dict[str, float] | None,
    month: str,
    now_pe: float,
) -> float:
    """Lowest PE the cap may leave for `month`: current position + what is booked.

    Returns 0.0 when the pair has no booked WRO, which makes it a no-op inside
    a `max(cap, ...)`.
    """
    if not cum_by_month:
        return 0.0
    booked = cum_by_month.get(month, 0.0)
    if booked <= 0:
        return 0.0
    return float(now_pe) + float(booked)
