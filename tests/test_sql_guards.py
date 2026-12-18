"""Text checks on SQL fixes that can't be run without Synapse.

These catch a fix being reverted or edited away. They do not prove the query
returns the right numbers.
"""
from __future__ import annotations

import re
from pathlib import Path

QUERIES = Path(__file__).resolve().parent.parent / "backend" / "queries"


def _sql(name: str) -> str:
    """Query text with -- comments removed, so a comment can't satisfy a check."""
    text = (QUERIES / name).read_text(encoding="utf-8")
    return re.sub(r"--[^\n]*", "", text)


def _section(text: str, start: str, end: str) -> str:
    i = text.index(start)
    return text[i:text.index(end, i)]


def test_live_exclusion_reads_daily_snapshot_not_live_table():
    """4b895e4: Fact_InventoryAmounts came back half-empty mid-reload and
    emitted merchants live for years as new pipeline (~38,500 PE phantom)."""
    live = _section(_sql("merchant_pipeline.sql"),
                    "#liveraw", "CREATE TABLE #liveAtSite")
    assert "Fact_InventoryDailySnapshot" in live
    assert "Fact_InventoryAmounts" not in live


def test_pipeline_divides_regional_demand_by_fc_count():
    """acf58ce: regional demand was attached in full to every FC."""
    sql = _sql("merchant_pipeline.sql")
    assert "CREATE TABLE #access_fc_count" in sql
    assert re.search(r"JOIN\s+#access_fc_count", sql)


def test_merchant_fc_week_does_not_demand_yesterdays_snapshot():
    """4b895e4: `SnapshotDate = DATEADD(DAY,-1,GETDATE())` returned 0 rows
    whenever yesterday's snapshot hadn't landed yet."""
    sql = re.sub(r"\s+", "", _sql("merchant_fc_week.sql")).upper()
    assert "SNAPSHOTDATE=DATEADD(DAY,-1" not in sql
    assert "SNAPSHOTDATE=CAST(DATEADD(DAY,-1" not in sql
    assert "MAX(S2.SNAPSHOTDATE)" in sql


def test_merchant_dims_average_excludes_impossible_rows():
    """fc23060: two rows with 24M-inch sides priced 583 test shirts at 7.7e16 PE."""
    merch = _section(_sql("inbound_wro.sql"), "merch_dims AS", "FROM dbo.FACT_Item")
    assert re.search(r"BETWEEN\s+0\.000001\s+AND\s+120(\.0)?", merch)


def test_hist_inbound_boundary_uses_min_of_day_and_window_median():
    """200d490: one bad PHX-3 reading booked 120.4M units of Nov inbound."""
    sql = _sql("hist_inbound_v2.sql")
    assert re.search(r"SELECT\s+-3\s+AS\s+Offset", sql)
    assert "MedianQty" in sql
    assert re.search(
        r"CASE\s+WHEN\s+x\.DayOfQty\s*<\s*x\.MedianQty\s+THEN\s+x\.DayOfQty\s+ELSE\s+x\.MedianQty",
        sql)
