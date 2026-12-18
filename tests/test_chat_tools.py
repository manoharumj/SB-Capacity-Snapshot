"""Chat agent tools, on a hand-built ChatContext. No API calls, no data/ files."""
import json

import pytest

from backend.chat_agent.context import ChatContext
from backend.chat_agent import tools as T


def _site(name, region, util, fill=50.0, **kw):
    return {"SiteName": name, "regionname": region, "weekstart": "2026-12-11",
            "loc_cube_util_pct": util, "loc_fill_pct": fill, "product_cube_pct": util + 5,
            "PE_util_pct": util, "Total_cube_capacity": 600000.0, **kw}


@pytest.fixture
def ctx():
    return ChatContext.from_parts(
        payload={
            "sites": [
                _site("ABE-1 Bethlehem (PA)", "Northeast", 91.0, WC_Haz_flag=1),
                _site("ABE-2 Allentown (PA)", "Northeast", 70.0),
                _site("MDW-10 Chicago (IL)", "Midwest", 55.0),
                _site("MDW-11 Elk Grove (IL)", "Midwest", 78.0),
            ],
            "site_history": [
                {"SiteName": "ABE-1 Bethlehem (PA)", "weekstart": d, "loc_cube_util_pct": 80 + i}
                for i, d in enumerate(["2026-08-02", "2026-09-06", "2026-09-27", "2026-10-04", "2026-10-11",
                                       "2026-10-18", "2026-10-25", "2026-11-01", "2026-11-08", "2026-11-15",
                                       "2026-12-10", "2026-12-11"])
            ],
            "regions": [{"regionname": "Northeast", "med_loc_cube_util": 80.5, "med_loc_fill": 50, "total_sqft": 900000}],
            "data_source": "excel",
        },
        pipeline_rows=[
            {"UserId": 1, "SiteName": "ABE-1 Bethlehem (PA)", "Region": "Northeast", "CompanyName": "Acme Socks",
             "PEs": 300, "expected_arrival": "2027-01-15", "pipeline_freshness": "Active", "Email": "x@y.com"},
            {"UserId": 2, "SiteName": "ABE-1 Bethlehem (PA)", "Region": "Northeast", "CompanyName": "Old Co",
             "PEs": 900, "expected_arrival": "2026-03-01", "pipeline_freshness": "Stale"},
            {"UserId": 3, "SiteName": "MDW-10 Chicago (IL)", "Region": "Midwest", "CompanyName": "Beta Labs",
             "PEs": 50, "expected_arrival": "2027-03-01", "pipeline_freshness": "Future"},
        ],
        planning={
            "network": {"current_pct": 72.0, "w13_pct": 76.0, "w26_pct": 79.0, "st_status": "Watch", "mt_status": "Watch"},
            "sites": {"ABE-1 Bethlehem (PA)": {"current_pct": 91, "is_closing": False,
                                              "st": {"w4_pct": 92, "w8_pct": 93, "w13_pct": 94, "status": "At Risk",
                                                     "wro_cube": 6000, "pipeline_cube": 18000},
                                              "mt": {"w26_pct": 96, "status": "At Risk"}}},
            "short_term": {"at_risk": [{"site": "ABE-1 Bethlehem (PA)", "proj_pct": 94, "current_pct": 91, "delta": 3}],
                           "needs_fill": [{"site": "MDW-10 Chicago (IL)", "proj_pct": 54, "current_pct": 55, "delta": -1}]},
        },
        site_forecast={"launches": [{"name": "ATL-14 Atlanta (GA)", "region": "Southeast", "open_date": "2027-02-01", "sqft": 200000}],
                       "closing_2027": [{"name": "MDW-10 Chicago (IL)", "region": "Midwest", "close_date": "2027-06-30", "sqft": 100000}]},
        inbound_wro=[
            {"Date": "2026-12-20", "SiteName": "ABE-1 Bethlehem (PA)", "UserId": 1, "Inbound_Units": 1000, "Inbound_Cube": 1200.0},
            {"Date": "2027-01-05", "SiteName": "ABE-1 Bethlehem (PA)", "UserId": 7, "Inbound_Units": 10, "Inbound_Cube": None},
            {"Date": "2027-01-05", "SiteName": "MDW-11 Elk Grove (IL)", "UserId": 1, "Inbound_Units": 500, "Inbound_Cube": 600.0},
        ],
        merchants=[{"UserId": 1, "CompanyName": "Acme Socks", "Email": "x@y.com"},
                   {"UserId": 7, "CompanyName": "Zed Corp"}],
        admin_notes=[{"scope": "site", "target": "MDW-10 Chicago (IL)", "type": "exit", "text": "Lease ends",
                      "created_at": "2026-11-01T00:00:00"}],
    )


@pytest.mark.parametrize("q", ["ABE-1", "abe-1", "abe1", "ABE 1", "ABE-1 Bethlehem (PA)", "bethlehem"])
def test_resolve_site_accepts_code_name_and_case(ctx, q):
    assert T.resolve_site(ctx, q) == "ABE-1 Bethlehem (PA)"


def test_unknown_site_is_an_error_not_a_guess(ctx):
    result, is_error = T.run_tool(ctx, "get_site", {"site": "XYZ-9"})
    assert is_error and "No site called 'XYZ-9'" in result["error"]


def test_ambiguous_site_is_an_error(ctx):
    with pytest.raises(T.ToolError, match="several sites"):
        T.resolve_site(ctx, "ABE")


def test_invalid_input_returns_invalid_json_error(ctx):
    result, is_error = T.run_tool(ctx, "list_sites", {"limit": "lots"})
    assert is_error and "INVALID_JSON" in result
    result, is_error = T.run_tool(ctx, "get_site", "ABE-1")
    assert is_error and "INVALID_JSON" in result


def test_unknown_tool(ctx):
    assert T.run_tool(ctx, "drop_tables", {})[1] is True


def test_list_sites_status_and_sort(ctx):
    res, err = T.run_tool(ctx, "list_sites", {"status": "At Risk"})
    assert not err and [s["site"] for s in res["sites"]] == ["ABE-1 Bethlehem (PA)"]
    res, _ = T.run_tool(ctx, "list_sites", {"region": "midwest", "order": "asc"})
    assert [s["site"] for s in res["sites"]] == ["MDW-10 Chicago (IL)", "MDW-11 Elk Grove (IL)"]
    assert res["total_matches"] == 2


def test_list_sites_sort_by_projection_puts_missing_last(ctx):
    res, _ = T.run_tool(ctx, "list_sites", {"sort_by": "projected_w13_pct"})
    assert res["sites"][0]["site"] == "ABE-1 Bethlehem (PA)"
    assert res["sites"][0]["projected_w13_pct"] == 94


def test_get_site_combines_sources(ctx):
    res, err = T.run_tool(ctx, "get_site", {"site": "ABE-1"})
    assert not err
    assert res["status"] == "At Risk" and res["capabilities"] == ["hazmat"]
    assert res["projection"]["w13_pct"] == 94
    assert res["open_inbound_wro"] == {"rows": 2, "cube_cuft": 1200, "pe": 20.0, "units": 1010}
    # stale pipeline row is not counted
    assert res["pipeline"]["merchants"] == 1 and res["pipeline"]["total_pe"] == 300
    # history older than 12 weeks is cut at snapshot time; the tool shows the last 8 points
    # one point per ISO week (12-10 and 12-11 share a week), last 8 weeks
    trend = res["util_trend_weekly"]
    assert len(trend) == 8 and trend[-1]["date"] == "2026-12-11"
    assert "2026-12-10" not in [p["date"] for p in trend]


def test_get_site_shows_exit_and_admin_note(ctx):
    res, _ = T.run_tool(ctx, "get_site", {"site": "MDW-10"})
    assert res["site_plan_events"][0]["kind"] == "exit"
    assert res["admin_notes"][0]["text"] == "Lease ends"


def test_search_pipeline_filters(ctx):
    res, _ = T.run_tool(ctx, "search_pipeline", {"arriving_after": "2027-02-01"})
    assert [r["merchant"] for r in res["rows"]] == ["Beta Labs"]
    res, _ = T.run_tool(ctx, "search_pipeline", {"region": "North East"})
    assert res["total_pe"] == 300


def test_inbound_wro_grouping(ctx):
    res, _ = T.run_tool(ctx, "get_inbound_wro", {"group_by": "merchant"})
    assert res["total"]["cube_cuft"] == 1800 and res["total"]["pe"] == 30.0
    assert res["groups"][0] == {"merchant": "Acme Socks", "cube_cuft": 1800, "pe": 30.0, "units": 1500}
    res, _ = T.run_tool(ctx, "get_inbound_wro", {"group_by": "month", "region": "Northeast"})
    assert [g["month"] for g in res["groups"]] == ["2026-12", "2027-01"]


def test_find_merchant(ctx):
    res, err = T.run_tool(ctx, "find_merchant", {"query": "acme"})
    assert not err and res["merchants"][0]["user_id"] == 1
    assert {w["site"] for w in res["open_inbound_wro_by_site"]} == {"ABE-1 Bethlehem (PA)", "MDW-11 Elk Grove (IL)"}
    assert T.run_tool(ctx, "find_merchant", {"query": "nobody"})[1] is True


def test_network_outlook(ctx):
    res, _ = T.run_tool(ctx, "get_network_outlook", {"horizon": "short_term"})
    assert res["network"]["w13_pct"] == 76.0
    assert res["short_term"]["at_risk"][0]["projected_pct"] == 94
    assert "mid_term" not in res


def test_site_plan_events(ctx):
    res, _ = T.run_tool(ctx, "list_site_plan_events", {"kind": "launch"})
    assert [e["name"] for e in res["events"]] == ["ATL-14 Atlanta (GA)"]


def test_snapshot_round_trip_drops_email_and_stale(ctx, tmp_path):
    path = ctx.save(tmp_path / "snap.json")
    raw = path.read_text(encoding="utf-8")
    assert "x@y.com" not in raw and "Old Co" not in raw
    again = ChatContext.load(path)
    assert T.run_tool(again, "get_site", {"site": "ABE-1"}) == T.run_tool(ctx, "get_site", {"site": "ABE-1"})


def test_schemas_are_valid_tool_definitions():
    for s in T.tool_schemas():
        assert s["eager_input_streaming"] is True
        assert s["input_schema"]["type"] == "object"
        json.dumps(s)


def test_known_site_codes_include_launches(ctx):
    assert {"ABE-1", "MDW-10", "ATL-14"} <= T.known_site_codes(ctx)


def test_from_parts_accepts_dataframes():
    import pandas as pd
    ctx = ChatContext.from_parts(
        payload={"sites": pd.DataFrame([_site("ABE-1 Bethlehem (PA)", "Northeast", 91.0)])},
        pipeline_rows=pd.DataFrame([{"SiteName": "ABE-1 Bethlehem (PA)", "PEs": 5.0, "pipeline_freshness": "Active",
                                     "expected_arrival": pd.Timestamp("2027-01-02")}]),
        inbound_wro=pd.DataFrame(), merchants=pd.DataFrame([{"UserId": 1, "CompanyName": "A"}]))
    assert len(ctx.sites) == 1 and ctx.pipeline[0]["expected_arrival"] == "2027-01-02"


@pytest.mark.parametrize("name,code", [("ABE-1 Bethlehem (PA)", "ABE-1"), ("CJ Logistics (PA: ABE-5)", "ABE-5"),
                                       ("GPA Logistics - US SE Hub 1 (GA: NA-15)", "NA-15")])
def test_site_code_reads_site_plan_names(name, code):
    assert T.site_code(name) == code


def test_site_with_no_util_has_no_data_status():
    ctx = ChatContext.from_parts(payload={"sites": [{"SiteName": "SYD-4 Sydney 4 (NSW)", "regionname": "Australia"}]})
    assert T.run_tool(ctx, "get_region_summary", {})[0]["regions"][0]["status_counts"] == {"No data": 1}
