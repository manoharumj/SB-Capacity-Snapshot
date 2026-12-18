"""divergence_screen regressions.

acf58ce (2026-11-25): one regional commitment attached in full to every site
the merchant could land at (Our Place 4,000 PE against 2,000), and the
duplicate-account flag that first shipped flagging nothing because NaN is
truthy.

2026-11-17: landed commitments counted again as future demand (Hope Pass,
DFW-15).

fc23060 (2026-12-09): _book_evidence raised AttributeError on the inbound_wro
sheet, which has no ETA_original column.
"""
from __future__ import annotations

import pandas as pd
import pytest

import backend.divergence_screen as ds

AS_OF = "2026-12-01"


def _frame(rows):
    """rows: (SiteName, UserId, Region, Current PE)."""
    df = pd.DataFrame(rows, columns=["SiteName", "UserId", "Region", "Current PE"])
    return df.set_index(["SiteName", "UserId"])


def _commitments(rows):
    """rows: (UserId, Region, committed_PEs, committed_arrival_date)."""
    return pd.DataFrame(rows, columns=["UserId", "Region", "committed_PEs",
                                       "committed_arrival_date"])


# ── one commitment, many sites: allocate, don't duplicate ──────────────────

def test_commitment_split_by_current_position():
    frame = _frame([("WC-1", 1, "West", 300.0), ("WC-2", 1, "West", 100.0)])
    com = _commitments([(1, "West", 800.0, "2026-10-01")])
    out = ds._committed_by_site(com, frame)
    assert out["Committed PE"].sum() == pytest.approx(800.0)
    assert out.loc[("WC-1", 1), "Committed PE"] == pytest.approx(600.0)
    assert out.loc[("WC-2", 1), "Committed PE"] == pytest.approx(200.0)


def test_commitment_split_evenly_when_merchant_holds_nothing():
    """Our Place: 2,000 PE across two West sites must total 2,000, not 4,000."""
    frame = _frame([("WC-1", 7, "West", 0.0), ("WC-2", 7, "West", 0.0)])
    com = _commitments([(7, "West", 2000.0, "2026-12-15")])
    out = ds._committed_by_site(com, frame)
    assert out["Committed PE"].tolist() == pytest.approx([1000.0, 1000.0])


def test_commitment_does_not_leak_to_other_region():
    frame = _frame([("WC-1", 1, "West", 50.0), ("NE-1", 1, "Northeast", 50.0)])
    com = _commitments([(1, "West", 400.0, "2026-10-01")])
    out = ds._committed_by_site(com, frame)
    assert out.loc[("WC-1", 1), "Committed PE"] == pytest.approx(400.0)
    assert pd.isna(out.loc[("NE-1", 1), "Committed PE"])


# ── landed commitments ─────────────────────────────────────────────────────

def _mm(rows):
    """rows: (SiteName, UserId, Region, Month, PE)."""
    return pd.DataFrame(rows, columns=["SiteName", "UserId", "Region", "Month", "PE"])


@pytest.mark.parametrize("date, now_pe, expected", [
    ("2026-09-29", 16.8, True),    # due and stock has arrived: Hope Pass
    ("2027-01-15", 16.8, False),   # not yet due: genuine future demand
    ("2026-09-29", 0.0, False),    # due but nothing in the building yet
])
def test_commitment_materialised(date, now_pe, expected):
    mm = _mm([("DFW-15", 431761, "Texas", "Now", now_pe),
              ("DFW-15", 431761, "Texas", "2027-01", 349.4)])
    com = _commitments([(431761, "Texas", 300.0, date)])
    out = ds.materialised_commitments(mm, com, as_of=AS_OF)
    assert bool(out["Commitment Materialised"].iloc[0]) is expected


# ── duplicate accounts ─────────────────────────────────────────────────────

def _screen(rows):
    """rows: (SiteName, UserId, CompanyName, bucket, Current PE).

    Verdict starts as None everywhere, which pandas stores as NaN: the exact
    shape that made the first version flag nothing.
    """
    df = pd.DataFrame(rows, columns=["SiteName", "UserId", "CompanyName",
                                     "bucket", "Current PE"])
    df["Verdict"] = None
    return df.set_index(["SiteName", "UserId"])


def test_duplicate_account_flagged_despite_nan_verdicts():
    """Saatva @ MKE-2: one onboarding under two UserIds."""
    out = ds._flag_duplicate_accounts(_screen([
        ("MKE-2", 431973, "Saatva Inc", "pipeline_only", 0.0),
        ("MKE-2", 434024, "Saatva LLC", "pipeline_only", 0.0),
    ]))
    assert out["Verdict"].tolist() == ["duplicate account", "duplicate account"]


def test_names_differing_only_by_geography_not_merged():
    """Bartesian CA and Bartesian US are separate legal entities."""
    out = ds._flag_duplicate_accounts(_screen([
        ("ONT-1", 1, "Bartesian CA", "pipeline_only", 0.0),
        ("ONT-1", 2, "Bartesian US", "pipeline_only", 0.0),
    ]))
    assert out["Verdict"].isna().all()


def test_accounts_holding_stock_not_flagged():
    """Two accounts both holding inventory are real stock, not a projection error."""
    out = ds._flag_duplicate_accounts(_screen([
        ("ABE-1", 1, "Containers Plus", "established", 120.0),
        ("ABE-1", 2, "Containers Plus Inc", "pipeline_only", 40.0),
    ]))
    assert out["Verdict"].isna().all()


def test_same_name_at_different_sites_not_flagged():
    out = ds._flag_duplicate_accounts(_screen([
        ("MKE-2", 1, "Saatva", "pipeline_only", 0.0),
        ("ONT-1", 2, "Saatva", "pipeline_only", 0.0),
    ]))
    assert out["Verdict"].isna().all()


# ── _book_evidence without ETA_original ────────────────────────────────────

IDX = pd.MultiIndex.from_tuples([("PHX-3", 1), ("PHX-3", 2)], names=["SiteName", "UserId"])


def _book(with_eta: bool):
    df = pd.DataFrame({
        "SiteName": ["PHX-3", "PHX-3", "PHX-3"],
        "UserId": [1, 1, 2],
        "WroId": [10, 11, 12],
        "Inbound_Cube": [600.0, 120.0, 60.0],
        "Date": ["2026-12-07", "2026-12-14", "2026-12-07"],
    })
    if with_eta:
        df["ETA_original"] = ["2026-11-01", "2026-12-14", "2026-12-07"]
    return df


def test_book_evidence_sheet_path_does_not_crash():
    """The inbound_wro sheet has no ETA_original; this raised before fc23060."""
    ev = ds._book_evidence(_book(with_eta=False), IDX)
    assert ev.loc[("PHX-3", 1), "Booked WRO PE"] == pytest.approx(12.0)
    assert ev.loc[("PHX-3", 1), "Open WROs"] == 2


def test_book_evidence_past_due_unknown_not_zero_without_eta():
    """Unknowable must read as NA, never as 'nothing is past due'.

    Until 2026-12-18 groupby().sum() turned the all-NA groups back into 0.0.
    """
    ev = ds._book_evidence(_book(with_eta=False), IDX)
    assert ev["Past-Due WRO PE"].isna().all()


def test_book_evidence_past_due_with_eta():
    ev = ds._book_evidence(_book(with_eta=True), IDX)
    assert ev.loc[("PHX-3", 1), "Past-Due WRO PE"] == pytest.approx(10.0)
    assert ev.loc[("PHX-3", 2), "Past-Due WRO PE"] == pytest.approx(0.0)
