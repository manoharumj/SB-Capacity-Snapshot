"""
Single source of truth for how this project WRITES .xlsx workbooks.

Added 2026-11-16 as part of the gastank-chain speed work.

WHY THIS EXISTS
---------------
The export chain writes the same two enormous sheets over and over. Measured on
the real data/gastank_v3_2026-11-16_fully_normalized.xlsx (14.7 MB, 9 sheets):

    write all 9 sheets, engine="openpyxl"    81.8 s
    write all 9 sheets, engine="xlsxwriter"  68.2 s   (-16.6%, and 12.9 MB vs 14.7)

merchant_mom (60,831 x 45) and export (6,759 x 191) are ~97% of that; in
gastank_v3.xlsx their sheet XML is 138.1 MB and 63.1 MB uncompressed against
1.9 MB for every other sheet combined. The chain makes 4-5 full passes over that
pair, so the engine choice is worth roughly a minute per run for a one-word
change that cannot alter a value: pandas produces the cell values, the engine
only serialises them.

THE CATCH, AND WHY YOU SHOULD NOT JUST SED THE ENGINE NAME
----------------------------------------------------------
xlsxwriter CANNOT APPEND. It has no mode="a" and no if_sheet_exists. One call
site needs that -- build_gastank_v2.py picks mode="a"/"replace" when OUTPUT_PATH
already exists -- so a blanket swap would break it. This helper picks the engine
from the mode instead of asking every call site to remember the rule:

    mode="w" (or unset)  ->  xlsxwriter   (fast path, the common case)
    mode="a"             ->  openpyxl     (only engine that can append)

Note the full-refresh checklist already moves gastank_v3.xlsx aside so that
writer takes mode="w" anyway -- so on the chain even that site gets the fast
path, and the append branch is there for ad-hoc runs.

USAGE
-----
    from backend.xl_writer import excel_writer
    with excel_writer(path) as xw:                      # fast, mode="w"
        df.to_excel(xw, sheet_name="merchant_mom", index=False)

    with excel_writer(path, mode="a",
                      if_sheet_exists="replace") as xw:  # falls back to openpyxl
        ...

Pass engine= explicitly to override the choice (e.g. to A/B the two engines).

THE OTHER TRAP: POST-WRITE FORMATTING
-------------------------------------
xlsxwriter and openpyxl expose completely different workbook objects, so ANY
code that reaches into `xw.book` after writing is engine-specific. openpyxl's
Workbook is subscriptable (`wb["merchant_mom"]`) and carries PatternFill / Font /
Alignment / freeze_panes / column_dimensions; xlsxwriter's has none of that and
raises `TypeError: 'Workbook' object is not subscriptable`.

build_gastank_v2.write_xlsx does exactly this -- header styling, frozen panes
and _autosize -- so that ONE call site pins engine="openpyxl" on purpose. It is
commented there. Before switching any other writer to the fast path, grep its
block for `xw.book`, `xw.sheets`, `freeze_panes`, `column_dimensions` and the
openpyxl.styles imports. As of 2026-11-16 build_gastank_v2 is the only one.
"""
from __future__ import annotations

from typing import Any

import pandas as pd

# Engines, named once. If xlsxwriter is ever uninstalled, change FAST_ENGINE to
# "openpyxl" here and the whole chain reverts -- no call site changes.
FAST_ENGINE = "xlsxwriter"   # write-only, ~17% faster, smaller files
APPEND_ENGINE = "openpyxl"   # the only engine that can append to an existing book


def excel_writer(path, mode: str = "w", engine: str | None = None,
                 **kwargs: Any) -> pd.ExcelWriter:
    """
    Return a pd.ExcelWriter with the right engine for `mode`.

    Use exactly like pd.ExcelWriter. The only difference is that the engine is
    chosen for you: xlsxwriter for writes, openpyxl for appends.
    """
    if engine is None:
        engine = APPEND_ENGINE if mode == "a" else FAST_ENGINE

    # if_sheet_exists is an append-only option; pandas raises if it is passed
    # alongside mode="w". Drop it on the write path so callers can pass the same
    # kwargs dict either way.
    if mode != "a":
        kwargs.pop("if_sheet_exists", None)

    return pd.ExcelWriter(path, engine=engine, mode=mode, **kwargs)
