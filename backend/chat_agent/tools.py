"""Read-only tools the chat agent calls. Each is a pure function of a ChatContext.

Conventions every tool follows, so the model can rely on them:
* Percentages are 0-100, rounded to 1 dp. Cube is cu ft. PE = cube / 60.
* Site arguments accept the code ("ABE-1"), the full name, or any case.
  An unknown site raises ToolError listing close matches, so the model says
  "not found" instead of guessing.
* Results are small JSON dicts. Long lists are cut to `limit` and report
  `total_matches` so the model knows when it is seeing a slice.
"""
from __future__ import annotations

import difflib
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Callable, Literal, Optional

from pydantic import BaseModel, Field, ValidationError

from backend.chat_agent.context import ChatContext
from backend.pe_factors import CUFT_PER_PE
from backend.status import AT_RISK_PCT, ON_TRACK_PCT, WATCH_PCT, status_for

Status = Literal["At Risk", "Watch", "On Track", "Needs Fill"]


class ToolError(Exception):
    """A problem with the request (bad site, empty filter) reported back to the model."""


# ── helpers ────────────────────────────────────────────────────────────────
def _r(v, nd=1):
    try:
        return None if v is None else round(float(v), nd)
    except (TypeError, ValueError):
        return None


def _pe(cube):
    return None if cube is None else round(float(cube) / CUFT_PER_PE, 1)


SITE_CODE_RE = re.compile(r"\b([A-Z]{2,3}-\d{1,2})\b")


def site_code(name: str) -> str:
    """'ABE-1 Bethlehem (PA)' -> 'ABE-1'; Site Plan style 'CJ Logistics (PA: ABE-5)' -> 'ABE-5'."""
    m = SITE_CODE_RE.search((name or "").upper())
    return m.group(1) if m else (name or "").split(" ")[0].upper()


def resolve_site(ctx: ChatContext, query: str) -> str:
    """Return the canonical SiteName for a code / name / substring, or raise ToolError."""
    q = (query or "").strip()
    if not q:
        raise ToolError("site is required")
    names = _all_site_names(ctx)
    ql = q.lower()
    for n in names:
        if n.lower() == ql or site_code(n).lower() == ql:
            return n
    # "ABE 1" / "abe1" -> "ABE-1"
    m = re.fullmatch(r"([a-z]{3})[\s\-_]?(\d+)", ql)
    if m:
        code = f"{m.group(1)}-{m.group(2)}".upper()
        for n in names:
            if site_code(n) == code:
                return n
    subs = [n for n in names if ql in n.lower()]
    if len(subs) == 1:
        return subs[0]
    close = subs[:8] or difflib.get_close_matches(q, names + [site_code(n) for n in names], n=5, cutoff=0.5)
    hint = f" Close matches: {', '.join(close)}." if close else ""
    if len(subs) > 1:
        raise ToolError(f"'{q}' matches several sites; be specific.{hint}")
    raise ToolError(f"No site called '{q}' exists in the network data.{hint}")


def _all_site_names(ctx: ChatContext) -> list[str]:
    names = {s["SiteName"] for s in ctx.sites if s.get("SiteName")}
    names |= set((ctx.planning.get("sites") or {}).keys())
    return sorted(names)


def _site_row(ctx: ChatContext, name: str) -> dict:
    for s in ctx.sites:
        if s.get("SiteName") == name:
            return s
    return {}


def _regions(ctx: ChatContext) -> list[str]:
    return sorted({s.get("regionname") for s in ctx.sites if s.get("regionname")})


def resolve_region(ctx: ChatContext, query: str) -> str:
    regions = _regions(ctx)
    ql = (query or "").strip().lower().replace(" ", "")
    for r in regions:
        if r.lower().replace(" ", "") == ql:
            return r
    subs = [r for r in regions if ql and ql in r.lower().replace(" ", "")]
    if len(subs) == 1:
        return subs[0]
    raise ToolError(f"No region called '{query}'. Regions: {', '.join(regions)}.")


def _flags(row: dict) -> list[str]:
    labels = {
        "WC_Haz_flag": "hazmat", "WC_DG_flag": "dangerous goods", "WC_TempControl_flag": "temp control",
        "GMP_GFSI_flag": "GMP/GFSI", "WC_B2B_flag": "B2B", "WC_Class2_flag": "class 2",
        "WC_Class3_flag": "class 3", "WC_Class4_9_flag": "class 4-9",
    }
    out = []
    for k, label in labels.items():
        v = row.get(k)
        if v in (1, True, "1", "Y", "Yes", "yes", "TRUE", "True") or (isinstance(v, (int, float)) and v and v > 0):
            out.append(label)
    return out


def _site_summary(row: dict) -> dict:
    util = row.get("loc_cube_util_pct")
    return {
        "site": row.get("SiteName"),
        "region": row.get("regionname"),
        "loc_cube_util_pct": _r(util),
        "loc_fill_pct": _r(row.get("loc_fill_pct")),
        "product_cube_pct": _r(row.get("product_cube_pct")),
        "status": status_for(float(util)) if util is not None else "No data",
    }


def _date(s) -> Optional[str]:
    return str(s)[:10] if s else None


def _notes_for(ctx: ChatContext, site: str | None = None, region: str | None = None) -> list[dict]:
    out = []
    code = site_code(site) if site else None
    for n in ctx.admin_notes:
        scope, target = n.get("scope"), str(n.get("target") or "")
        hit = (scope == "network"
               or (site and scope == "site" and (target == site or site_code(target) == code))
               or (region and scope == "region" and target.lower() == region.lower()))
        if hit:
            out.append({"type": n.get("type"), "target": target or "network",
                        "text": n.get("text"), "date": _date(n.get("created_at"))})
    return out


# ── tool inputs ────────────────────────────────────────────────────────────
class ListSitesIn(BaseModel):
    region: Optional[str] = None
    status: Optional[Status] = None
    sort_by: Literal["loc_cube_util_pct", "loc_fill_pct", "product_cube_pct",
                     "projected_w13_pct", "projected_w26_pct"] = "loc_cube_util_pct"
    order: Literal["desc", "asc"] = "desc"
    limit: int = Field(15, ge=1, le=100)


class SiteIn(BaseModel):
    site: str


class RegionIn(BaseModel):
    region: Optional[str] = None


class NetworkIn(BaseModel):
    horizon: Literal["short_term", "mid_term", "both"] = "both"


class PipelineIn(BaseModel):
    site: Optional[str] = None
    region: Optional[str] = None
    merchant: Optional[str] = None
    arriving_after: Optional[str] = None
    arriving_before: Optional[str] = None
    min_pe: Optional[float] = None
    limit: int = Field(15, ge=1, le=100)


class WroIn(BaseModel):
    site: Optional[str] = None
    region: Optional[str] = None
    merchant: Optional[str] = None
    start: Optional[str] = None
    end: Optional[str] = None
    group_by: Literal["site", "merchant", "month"] = "site"
    limit: int = Field(15, ge=1, le=100)


class MerchantIn(BaseModel):
    query: str = Field(..., description="Company name (partial ok) or numeric UserId")
    limit: int = Field(10, ge=1, le=50)


class EventsIn(BaseModel):
    kind: Literal["launch", "exit", "all"] = "all"
    region: Optional[str] = None
    start: Optional[str] = None
    end: Optional[str] = None


# ── tool implementations ──────────────────────────────────────────────────
def list_sites(ctx: ChatContext, a: ListSitesIn) -> dict:
    region = resolve_region(ctx, a.region) if a.region else None
    plan_sites = ctx.planning.get("sites") or {}
    rows = []
    for s in ctx.sites:
        if region and s.get("regionname") != region:
            continue
        d = _site_summary(s)
        p = plan_sites.get(s.get("SiteName")) or {}
        d["projected_w13_pct"] = _r((p.get("st") or {}).get("w13_pct"))
        d["projected_w26_pct"] = _r((p.get("mt") or {}).get("w26_pct"))
        if p.get("is_closing"):
            d["closing"] = _date(p.get("close_date"))
        if a.status and d["status"] != a.status:
            continue
        rows.append(d)
    have = sorted((d for d in rows if d.get(a.sort_by) is not None),
                  key=lambda d: d[a.sort_by], reverse=(a.order == "desc"))
    rows = have + [d for d in rows if d.get(a.sort_by) is None]  # missing values last
    return {"filters": {"region": region, "status": a.status}, "sorted_by": f"{a.sort_by} {a.order}",
            "total_matches": len(rows), "sites": rows[: a.limit],
            "thresholds_pct": {"at_risk": AT_RISK_PCT, "watch": WATCH_PCT, "on_track": ON_TRACK_PCT}}


def get_site(ctx: ChatContext, a: SiteIn) -> dict:
    name = resolve_site(ctx, a.site)
    row = _site_row(ctx, name)
    out: dict = {"site": name, "as_of": _date(row.get("weekstart"))}
    if row:
        out.update(_site_summary(row))
        out.update({
            "site_status": row.get("SiteStatus"),
            "fc_type": row.get("FulfillmentCenterTypeDesc"),
            "total_cube_capacity_cuft": _r(row.get("Total_cube_capacity"), 0),
            "occupied_loc_cube_cuft": _r(row.get("Occ_loc_cube"), 0),
            "sb_sq_ft": _r(row.get("SB_Sq_ft"), 0),
            "capabilities": _flags(row),
            "launch_date": _date(row.get("launch_date")),
            "close_or_contract_end": _date(row.get("CloseOrContractEndDate")),
        })
    else:
        out["note"] = "No current metrics row for this site (it may be a planned launch)."

    hist = sorted((h for h in ctx.site_history if h.get("SiteName") == name),
                  key=lambda h: h.get("weekstart") or "")
    if hist:
        # History is weekly, then daily for the last 14 days: keep the last point of each week.
        by_week: dict = {}
        for h in hist:
            d = date.fromisoformat(_date(h["weekstart"]))
            by_week[d.isocalendar()[:2]] = h
        pts = list(by_week.values())[-8:]
        out["util_trend_weekly"] = [{"date": _date(h["weekstart"]), "loc_cube_util_pct": _r(h.get("loc_cube_util_pct"))}
                                    for h in pts]

    p = (ctx.planning.get("sites") or {}).get(name)
    if p:
        st, mt = p.get("st") or {}, p.get("mt") or {}
        out["projection"] = {
            "current_pct": _r(p.get("current_pct")),
            "w4_pct": _r(st.get("w4_pct")), "w8_pct": _r(st.get("w8_pct")),
            "w13_pct": _r(st.get("w13_pct")), "w13_status": st.get("status"),
            "w26_pct": _r(mt.get("w26_pct")), "w26_status": mt.get("status"),
            "wro_cube_13w_cuft": _r(st.get("wro_cube"), 0),
            "pipeline_cube_13w_cuft": _r(st.get("pipeline_cube"), 0),
            "is_closing": bool(p.get("is_closing")), "close_date": _date(p.get("close_date")),
        }

    wro = [w for w in ctx.inbound_wro if w.get("SiteName") == name]
    if wro:
        cube = sum(w.get("Inbound_Cube") or 0 for w in wro)
        out["open_inbound_wro"] = {"rows": len(wro), "cube_cuft": _r(cube, 0), "pe": _pe(cube),
                                   "units": int(sum(w.get("Inbound_Units") or 0 for w in wro))}

    pipe = sorted((r for r in ctx.pipeline if r.get("SiteName") == name),
                  key=lambda r: -(r.get("PEs") or 0))
    if pipe:
        out["pipeline"] = {"merchants": len(pipe), "total_pe": _r(sum(r.get("PEs") or 0 for r in pipe)),
                           "top": [_pipe_row(r) for r in pipe[:5]]}

    out["site_plan_events"] = [e for e in _events(ctx) if _same_site(e.get("name"), name)]
    notes = _notes_for(ctx, site=name)
    if notes:
        out["admin_notes"] = notes
    return out


def _same_site(event_name, site_name) -> bool:
    if not event_name:
        return False
    return event_name == site_name or site_code(event_name) == site_code(site_name)


def get_region_summary(ctx: ChatContext, a: RegionIn) -> dict:
    plan_regions = ctx.planning.get("regions") or {}
    if isinstance(plan_regions, list):
        plan_regions = {r.get("region") or r.get("regionname"): r for r in plan_regions}

    def _one(region: str) -> dict:
        sites = [_site_summary(s) for s in ctx.sites if s.get("regionname") == region]
        counts: dict = defaultdict(int)
        for s in sites:
            counts[s["status"]] += 1
        reg = next((r for r in ctx.regions if r.get("regionname") == region), {})
        pr = plan_regions.get(region) or {}
        d = {"region": region, "site_count": len(sites), "status_counts": dict(counts),
             "median_loc_cube_util_pct": _r(reg.get("med_loc_cube_util")),
             "median_loc_fill_pct": _r(reg.get("med_loc_fill")),
             "total_sq_ft": _r(reg.get("total_sqft"), 0)}
        if pr:
            d["capacity_weighted"] = {k: _r(pr.get(k)) for k in
                                      ("current_pct", "w13_pct", "w26_pct")}
            d["capacity_weighted"].update(st_status=pr.get("st_status"), mt_status=pr.get("mt_status"))
        return d, sites

    if a.region:
        region = resolve_region(ctx, a.region)
        d, sites = _one(region)
        d["sites"] = sorted(sites, key=lambda s: -(s["loc_cube_util_pct"] or 0))
        notes = _notes_for(ctx, region=region)
        if notes:
            d["admin_notes"] = notes
        return d
    return {"regions": [_one(r)[0] for r in _regions(ctx)]}


def get_network_outlook(ctx: ChatContext, a: NetworkIn) -> dict:
    net = ctx.planning.get("network") or {}
    if not net:
        raise ToolError("Planning projections are not available in the current data.")
    out = {"network": {k: _r(net.get(k)) if k.endswith("pct") else net.get(k)
                       for k in ("current_pct", "w4_pct", "w8_pct", "w13_pct", "w26_pct",
                                 "st_status", "mt_status") if k in net},
           "note": "Capacity-weighted Loc Cube Util %. Short term = week 13, mid term = week 26."}
    horizons = ("short_term", "mid_term") if a.horizon == "both" else (a.horizon,)
    for h in horizons:
        block = ctx.planning.get(h) or {}
        out[h] = {k: [{"site": x.get("site"), "projected_pct": _r(x.get("proj_pct")),
                       "current_pct": _r(x.get("current_pct")), "delta_pct": _r(x.get("delta"))}
                      for x in (block.get(k) or [])]
                  for k in ("at_risk", "needs_fill")}
    return out


def _pipe_row(r: dict) -> dict:
    return {"merchant": r.get("CompanyName"), "user_id": r.get("UserId"), "site": r.get("SiteName"),
            "region": r.get("Region"), "pe": _r(r.get("PEs")), "expected_arrival": _date(r.get("expected_arrival")),
            "stage": r.get("stage"), "probability": r.get("Probability"), "source": r.get("input_source"),
            "freshness": r.get("pipeline_freshness")}


def search_pipeline(ctx: ChatContext, a: PipelineIn) -> dict:
    site = resolve_site(ctx, a.site) if a.site else None
    region = a.region.strip().lower() if a.region else None
    merch = a.merchant.strip().lower() if a.merchant else None
    rows = []
    for r in ctx.pipeline:
        if site and r.get("SiteName") != site:
            continue
        if region and region.replace(" ", "") not in str(r.get("Region") or "").lower().replace(" ", ""):
            continue
        if merch and merch not in str(r.get("CompanyName") or "").lower() and merch != str(r.get("UserId")):
            continue
        arr = _date(r.get("expected_arrival")) or ""
        if a.arriving_after and (not arr or arr < a.arriving_after):
            continue
        if a.arriving_before and (not arr or arr > a.arriving_before):
            continue
        if a.min_pe is not None and (r.get("PEs") or 0) < a.min_pe:
            continue
        rows.append(r)
    rows.sort(key=lambda r: -(r.get("PEs") or 0))
    return {"scope": "Active and Future pipeline only (stale/unknown rows excluded)",
            "total_matches": len(rows), "total_pe": _r(sum(r.get("PEs") or 0 for r in rows)),
            "rows": [_pipe_row(r) for r in rows[: a.limit]]}


def get_inbound_wro(ctx: ChatContext, a: WroIn) -> dict:
    site = resolve_site(ctx, a.site) if a.site else None
    region = resolve_region(ctx, a.region) if a.region else None
    site_region = {s["SiteName"]: s.get("regionname") for s in ctx.sites if s.get("SiteName")}
    names = {str(m.get("UserId")): m.get("CompanyName") for m in ctx.merchants}
    merch = a.merchant.strip().lower() if a.merchant else None
    groups: dict = defaultdict(lambda: {"cube": 0.0, "units": 0, "rows": 0})
    total = {"cube": 0.0, "units": 0, "rows": 0}
    for w in ctx.inbound_wro:
        sn = w.get("SiteName")
        if site and sn != site:
            continue
        if region and site_region.get(sn) != region:
            continue
        uid = str(w.get("UserId"))
        if merch and merch != uid and merch not in str(names.get(uid) or "").lower():
            continue
        d = _date(w.get("Date")) or ""
        if a.start and d < a.start:
            continue
        if a.end and d > a.end:
            continue
        key = {"site": sn, "merchant": names.get(uid) or f"UserId {uid}", "month": d[:7]}[a.group_by]
        for g in (groups[key], total):
            g["cube"] += w.get("Inbound_Cube") or 0
            g["units"] += int(w.get("Inbound_Units") or 0)
            g["rows"] += 1
    ordered = sorted(groups.items(), key=(lambda kv: kv[0]) if a.group_by == "month" else (lambda kv: -kv[1]["cube"]))
    return {"scope": "Open inbound WROs (booked, not yet received)",
            "total": {"cube_cuft": _r(total["cube"], 0), "pe": _pe(total["cube"]),
                      "units": total["units"], "wro_rows": total["rows"]},
            "group_by": a.group_by, "groups_total": len(ordered),
            "groups": [{a.group_by: k, "cube_cuft": _r(v["cube"], 0), "pe": _pe(v["cube"]), "units": v["units"]}
                       for k, v in ordered[: a.limit]]}


def find_merchant(ctx: ChatContext, a: MerchantIn) -> dict:
    q = a.query.strip()
    ql = q.lower()
    hits = [m for m in ctx.merchants
            if str(m.get("UserId")) == q or ql in str(m.get("CompanyName") or "").lower()]
    pipe = [r for r in ctx.pipeline
            if str(r.get("UserId")) == q or ql in str(r.get("CompanyName") or "").lower()]
    if not hits and not pipe:
        raise ToolError(f"No merchant matching '{q}' in the merchant list or the active pipeline.")
    ids = {str(m.get("UserId")) for m in hits} | {str(r.get("UserId")) for r in pipe if r.get("UserId")}
    wro = defaultdict(float)
    for w in ctx.inbound_wro:
        if str(w.get("UserId")) in ids:
            wro[w.get("SiteName")] += w.get("Inbound_Cube") or 0
    return {"total_matches": len(hits),
            "merchants": [{"user_id": m.get("UserId"), "name": m.get("CompanyName"),
                           "category": m.get("PlanningCategory"), "segment": m.get("Fin_segment"),
                           "parent": m.get("Parent_Account")} for m in hits[: a.limit]],
            "pipeline": [_pipe_row(r) for r in pipe[: a.limit]],
            "open_inbound_wro_by_site": [{"site": s, "cube_cuft": _r(c, 0), "pe": _pe(c)}
                                         for s, c in sorted(wro.items(), key=lambda kv: -kv[1])][: a.limit]}


def _events(ctx: ChatContext) -> list[dict]:
    sf = ctx.site_forecast or {}
    out = []
    for l in sf.get("launches") or []:
        if l.get("is_placeholder"):
            continue
        out.append({"kind": "launch", "name": l.get("name"), "region": l.get("region"),
                    "date": _date(l.get("open_date")), "sq_ft": _r(l.get("sqft"), 0), "notes": l.get("notes")})
    for key in ("closing_2026", "closing_2027"):
        for c in sf.get(key) or []:
            out.append({"kind": "exit", "name": c.get("name"), "region": c.get("region"),
                        "date": _date(c.get("close_date")), "sq_ft": _r(c.get("sqft"), 0), "notes": c.get("notes")})
    return out


def list_site_plan_events(ctx: ChatContext, a: EventsIn) -> dict:
    rows = []
    for e in _events(ctx):
        if a.kind != "all" and e["kind"] != a.kind:
            continue
        if a.region and a.region.lower().replace(" ", "") not in str(e.get("region") or "").lower().replace(" ", ""):
            continue
        if a.start and (e["date"] or "") < a.start:
            continue
        if a.end and (not e["date"] or e["date"] > a.end):
            continue
        rows.append(e)
    rows.sort(key=lambda e: e["date"] or "9999")
    return {"source": "Site Plan.xlsx", "total_matches": len(rows), "events": rows}


# ── registry ──────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Tool:
    name: str
    model: type
    fn: Callable
    description: str

    def schema(self) -> dict:
        s = self.model.model_json_schema()
        s.pop("title", None)
        for p in s.get("properties", {}).values():
            p.pop("title", None)
        return {"name": self.name, "description": self.description,
                "input_schema": s, "eager_input_streaming": True}


TOOLS: list[Tool] = [
    Tool(name="list_sites", model=ListSitesIn, fn=list_sites, description=(
        "List fulfillment sites with current utilisation, status and 13/26-week projections. "
        "Filter by region or status (At Risk >=85%, Watch >=75%, On Track >=60%, Needs Fill <60% "
        "of Loc Cube Util), sort by any metric. Use for 'which sites...', rankings and counts.")),
    Tool(name="get_site", model=SiteIn, fn=get_site, description=(
        "Everything about one site: current metrics, capabilities, 8-point util trend, "
        "week 4/8/13/26 projection, open inbound WRO, top pipeline merchants, launch/exit plans, admin notes. "
        "Accepts a site code like 'ABE-1' or the full name.")),
    Tool(name="get_region_summary", model=RegionIn, fn=get_region_summary, description=(
        "Region rollups: median and capacity-weighted util, status counts, projections. "
        "With no region, returns every region; with a region, also lists its sites.")),
    Tool(name="get_network_outlook", model=NetworkIn, fn=get_network_outlook, description=(
        "Network-wide capacity-weighted util now and projected at weeks 4/8/13/26, plus the "
        "projected At Risk and Needs Fill site lists for the short term (wk13) and mid term (wk26).")),
    Tool(name="search_pipeline", model=PipelineIn, fn=search_pipeline, description=(
        "Search incoming merchants (Salesforce/JIRA pipeline, active and future only) by site, region, "
        "merchant name, arrival window (YYYY-MM-DD) or minimum PE. Returns rows sorted by PE and totals.")),
    Tool(name="get_inbound_wro", model=WroIn, fn=get_inbound_wro, description=(
        "Open inbound warehouse receiving orders (booked inventory not yet received): cube, PE and units, "
        "filtered by site, region, merchant or date window and grouped by site, merchant or month.")),
    Tool(name="find_merchant", model=MerchantIn, fn=find_merchant, description=(
        "Look up a merchant by company name or UserId: profile, pipeline rows and open inbound WRO by site.")),
    Tool(name="list_site_plan_events", model=EventsIn, fn=list_site_plan_events, description=(
        "Planned site launches and exits from the Site Plan, filterable by kind, region and date window.")),
]
TOOL_BY_NAME = {t.name: t for t in TOOLS}


def tool_schemas() -> list[dict]:
    return [t.schema() for t in TOOLS]


def run_tool(ctx: ChatContext, name: str, raw_input) -> tuple[dict, bool]:
    """Validate and run one tool call. Returns (result, is_error); never raises."""
    tool = TOOL_BY_NAME.get(name)
    if tool is None:
        return {"error": f"Unknown tool '{name}'."}, True
    if not isinstance(raw_input, dict):
        return {"INVALID_JSON": f"Tool input must be a JSON object, got {type(raw_input).__name__}."}, True
    try:
        args = tool.model.model_validate(raw_input)
    except ValidationError as exc:
        return {"INVALID_JSON": exc.errors(include_url=False, include_context=False)}, True
    try:
        return tool.fn(ctx, args), False
    except ToolError as exc:
        return {"error": str(exc)}, True
    except Exception as exc:  # a tool bug must not end the conversation
        return {"error": f"{type(exc).__name__}: {exc}"}, True


def known_site_codes(ctx: ChatContext) -> set[str]:
    codes = {site_code(n) for n in _all_site_names(ctx)}
    codes |= {site_code(e["name"]) for e in _events(ctx) if e.get("name")}
    codes |= {site_code(r.get("SiteName")) for r in ctx.pipeline if r.get("SiteName")}
    return {c for c in codes if c}


def today() -> str:
    return date.today().isoformat()
