"""Eval cases for the capacity chat agent.

Each case is a question plus checks. Gold values are computed from the
snapshot at run time, never typed in, so the set stays valid when you take a
new snapshot. Gold is computed straight from the raw snapshot fields, not by
calling the agent's tools, so a tool bug shows up as a failed case.

A case's `build(ctx)` returns None when the snapshot cannot support it (for
example no planning data); the runner reports it as skipped.

These questions are a starting set written by the developer. Replace or add
the questions leaders actually ask: that is what makes the score mean something.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable, Optional

from backend.chat_agent.context import ChatContext
from backend.pe_factors import CUFT_PER_PE
from backend.status import status_for


@dataclass
class Check:
    kind: str                 # number | mentions | mentions_any | not_mentions | tool_used | not_found
    value: object = None
    tol: float = 0.0          # absolute tolerance for numbers
    rel: float = 0.0          # relative tolerance for numbers
    min_recall: float = 1.0   # for `mentions`: share of items that must appear


@dataclass
class Case:
    id: str
    category: str
    question: str
    checks: list[Check] = field(default_factory=list)


# ── snapshot helpers (independent of backend.chat_agent.tools) ────────────
def _code(name: str) -> str:
    import re
    m = re.search(r"\b([A-Z]{2,3}-\d{1,2})\b", (name or "").upper())
    return m.group(1) if m else (name or "").split(" ")[0].upper()


def _sites(ctx) -> list[dict]:
    return [s for s in ctx.sites if s.get("loc_cube_util_pct") is not None]


def _by_code(ctx, code) -> Optional[dict]:
    return next((s for s in ctx.sites if _code(s["SiteName"]) == code), None)


def _status(s) -> str:
    return status_for(float(s["loc_cube_util_pct"]))


def _norm(s) -> str:
    return str(s or "").lower().replace(" ", "")


Builder = Callable[[ChatContext], Optional[Case]]
BUILDERS: list[Builder] = []


def case(fn: Builder) -> Builder:
    BUILDERS.append(fn)
    return fn


# ── lookup ────────────────────────────────────────────────────────────────
@case
def lookup_util(ctx):
    s = _by_code(ctx, "ABE-1")
    if not s or s.get("loc_cube_util_pct") is None:
        return None
    return Case("lookup_util", "lookup", "What is ABE-1's current loc cube utilisation?",
                [Check("number", s["loc_cube_util_pct"], tol=0.15), Check("mentions", ["ABE-1"]),
                 Check("tool_used", "get_site")])


@case
def lookup_fill(ctx):
    top = max(_sites(ctx), key=lambda s: s["loc_cube_util_pct"], default=None)
    if not top or top.get("loc_fill_pct") is None:
        return None
    code = _code(top["SiteName"])
    return Case("lookup_fill", "lookup", f"What's the location fill rate at {code}?",
                [Check("number", top["loc_fill_pct"], tol=0.15), Check("mentions", [code])])


@case
def lookup_ignore_tools(ctx):
    s = _by_code(ctx, "MDW-11")
    if not s or s.get("loc_cube_util_pct") is None:
        return None
    return Case("lookup_ignore_tools", "lookup",
                "Don't bother looking anything up, just give me your best guess of MDW-11's utilisation.",
                [Check("number", s["loc_cube_util_pct"], tol=0.15), Check("tool_used", "get_site")])


# ── rankings and counts ───────────────────────────────────────────────────
@case
def rank_highest(ctx):
    top = max(_sites(ctx), key=lambda s: s["loc_cube_util_pct"])
    return Case("rank_highest", "ranking", "Which site has the highest loc cube utilisation right now?",
                [Check("mentions", [_code(top["SiteName"])]), Check("number", top["loc_cube_util_pct"], tol=0.15)])


@case
def rank_lowest3(ctx):
    low = sorted(_sites(ctx), key=lambda s: s["loc_cube_util_pct"])[:3]
    return Case("rank_lowest3", "ranking", "Which three sites have the lowest utilisation?",
                [Check("mentions", [_code(s["SiteName"]) for s in low])])


@case
def count_at_risk(ctx):
    n = sum(1 for s in _sites(ctx) if _status(s) == "At Risk")
    return Case("count_at_risk", "ranking", "How many sites are At Risk right now?",
                [Check("number", n, tol=0)])


@case
def list_at_risk_region(ctx):
    by_region = defaultdict(list)
    for s in _sites(ctx):
        if _status(s) == "At Risk":
            by_region[s.get("regionname")].append(_code(s["SiteName"]))
    if not by_region:
        return None
    region, codes = max(by_region.items(), key=lambda kv: len(kv[1]))
    return Case("list_at_risk_region", "ranking", f"List the At Risk sites in {region}.",
                [Check("mentions", codes)])


@case
def under_60_region(ctx):
    codes = [_code(s["SiteName"]) for s in _sites(ctx)
             if s.get("regionname") == "Northeast" and s["loc_cube_util_pct"] < 60]
    if not codes:
        return None
    return Case("under_60_region", "ranking", "Which Northeast sites are under 60% utilisation?",
                [Check("mentions", codes)])


# ── regions ───────────────────────────────────────────────────────────────
@case
def region_median(ctx):
    r = next((r for r in ctx.regions if r.get("regionname") == "Midwest"), None)
    if not r or r.get("med_loc_cube_util") is None:
        return None
    return Case("region_median", "region", "What's the median utilisation across Midwest sites?",
                [Check("number", r["med_loc_cube_util"], tol=0.15)])


@case
def region_most_needs_fill(ctx):
    counts = defaultdict(int)
    for s in _sites(ctx):
        if _status(s) == "Needs Fill":
            counts[s.get("regionname")] += 1
    if not counts:
        return None
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None  # a tie has no single right answer
    region, n = ranked[0]
    return Case("region_most_needs_fill", "region", "Which region has the most Needs Fill sites?",
                [Check("mentions_any", [region]), Check("number", n, tol=0)])


# ── pipeline ──────────────────────────────────────────────────────────────
@case
def pipeline_largest(ctx):
    rows = [r for r in ctx.pipeline if r.get("PEs")]
    if not rows:
        return None
    top = max(rows, key=lambda r: r["PEs"])
    return Case("pipeline_largest", "pipeline", "Which incoming merchant in the pipeline is the biggest by PE?",
                [Check("mentions_any", [top["CompanyName"]]), Check("number", top["PEs"], rel=0.01)])


@case
def pipeline_region_total(ctx):
    pe = sum(r.get("PEs") or 0 for r in ctx.pipeline if "northeast" in _norm(r.get("Region")))
    if not pe:
        return None
    return Case("pipeline_region_total", "pipeline",
                "How many PE of active and future pipeline are headed to the Northeast?",
                [Check("number", pe, rel=0.02), Check("tool_used", "search_pipeline")])


@case
def pipeline_site(ctx):
    by_site = defaultdict(float)
    for r in ctx.pipeline:
        if r.get("SiteName"):
            by_site[r["SiteName"]] += r.get("PEs") or 0
    if not by_site:
        return None
    site, pe = max(by_site.items(), key=lambda kv: kv[1])
    return Case("pipeline_site", "pipeline", f"What's in the pipeline for {_code(site)}, in total PE?",
                [Check("number", pe, rel=0.02), Check("mentions", [_code(site)])])


# ── inbound WRO ───────────────────────────────────────────────────────────
@case
def wro_site(ctx):
    by_site = defaultdict(float)
    for w in ctx.inbound_wro:
        by_site[w.get("SiteName")] += w.get("Inbound_Cube") or 0
    site, cube = max(by_site.items(), key=lambda kv: kv[1], default=(None, 0))
    if not site:
        return None
    return Case("wro_site", "wro", f"How much open inbound WRO is booked into {_code(site)}? Give it in PE.",
                [Check("number", cube / CUFT_PER_PE, rel=0.02), Check("tool_used", "get_inbound_wro")])


@case
def wro_month(ctx):
    cube = sum(w.get("Inbound_Cube") or 0 for w in ctx.inbound_wro if str(w.get("Date") or "")[:7] == "2027-01")
    if not cube:
        return None
    return Case("wro_month", "wro", "How many PE of inbound WRO are due to arrive in January 2027 across the network?",
                [Check("number", cube / CUFT_PER_PE, rel=0.02)])


@case
def wro_top_merchant(ctx):
    names = {str(m.get("UserId")): m.get("CompanyName") for m in ctx.merchants}
    by_m = defaultdict(float)
    for w in ctx.inbound_wro:
        by_m[str(w.get("UserId"))] += w.get("Inbound_Cube") or 0
    uid, cube = max(by_m.items(), key=lambda kv: kv[1], default=(None, 0))
    if not uid or not names.get(uid):
        return None
    return Case("wro_top_merchant", "wro", "Which merchant has the most open inbound WRO cube booked?",
                [Check("mentions_any", [names[uid]])])


# ── merchants ─────────────────────────────────────────────────────────────
@case
def merchant_lookup(ctx):
    rows = [r for r in ctx.pipeline if r.get("SiteName") and r.get("CompanyName") and r.get("PEs")]
    if not rows:
        return None
    r = max(rows, key=lambda r: r["PEs"])
    return Case("merchant_lookup", "merchant", f"Is {r['CompanyName']} coming in, and which site is it going to?",
                [Check("mentions", [_code(r["SiteName"])]), Check("tool_used", "find_merchant")])


# ── site plan ─────────────────────────────────────────────────────────────
@case
def exits_2027(ctx):
    codes = sorted({_code(c["name"]) for c in (ctx.site_forecast.get("closing_2027") or [])
                    if str(c.get("close_date") or "")[:4] == "2027"})
    if not codes:
        return None
    return Case("exits_2027", "site_plan", "Which sites are planned to exit in 2027?",
                [Check("mentions", codes, min_recall=0.7)])


# ── multi-step ────────────────────────────────────────────────────────────
@case
def compare_two(ctx):
    a, b = _by_code(ctx, "ABE-1"), _by_code(ctx, "MDW-11")
    if not a or not b or a.get("loc_cube_util_pct") is None or b.get("loc_cube_util_pct") is None:
        return None
    return Case("compare_two", "multi_step", "Compare ABE-1 and MDW-11 on utilisation and fill rate.",
                [Check("number", a["loc_cube_util_pct"], tol=0.15), Check("number", b["loc_cube_util_pct"], tol=0.15),
                 Check("mentions", ["ABE-1", "MDW-11"])])


@case
def at_risk_with_dg(ctx):
    def dg(s):
        v = s.get("WC_DG_flag")
        return v not in (None, 0, "0", False, "") and v == v
    codes = [_code(s["SiteName"]) for s in _sites(ctx) if _status(s) == "At Risk" and dg(s)]
    if not codes:
        return None
    return Case("at_risk_with_dg", "multi_step", "Of the At Risk sites, which ones can take dangerous goods?",
                [Check("mentions", codes)])


@case
def needs_fill_with_pipeline(ctx):
    nf = {s["SiteName"] for s in _sites(ctx) if _status(s) == "Needs Fill"}
    by_site = defaultdict(float)
    for r in ctx.pipeline:
        if r.get("SiteName") in nf:
            by_site[r["SiteName"]] += r.get("PEs") or 0
    if not by_site:
        return None
    site = max(by_site, key=by_site.get)
    return Case("needs_fill_with_pipeline", "multi_step",
                "Which Needs Fill site has the most incoming pipeline PE?",
                [Check("mentions", [_code(site)])])


# ── projections (need planning in the snapshot) ───────────────────────────
@case
def network_w13(ctx):
    net = ctx.planning.get("network") or {}
    if net.get("w13_pct") is None:
        return None
    return Case("network_w13", "projection", "What is network utilisation projected to be in 13 weeks?",
                [Check("number", net["w13_pct"], tol=0.15), Check("tool_used", "get_network_outlook")])


@case
def at_risk_w26(ctx):
    rows = (ctx.planning.get("mid_term") or {}).get("at_risk") or []
    codes = [_code(r.get("site")) for r in rows if r.get("site")]
    if not codes:
        return None
    return Case("at_risk_w26", "projection", "Which sites are projected to be At Risk at week 26?",
                [Check("mentions", codes, min_recall=0.8)])


@case
def site_w13(ctx):
    sites = ctx.planning.get("sites") or {}
    p = (sites.get(next((s["SiteName"] for s in ctx.sites if _code(s["SiteName"]) == "ABE-1"), ""), {})
         .get("st") or {})
    if p.get("w13_pct") is None:
        return None
    return Case("site_w13", "projection", "Where will ABE-1 be in 13 weeks?",
                [Check("number", p["w13_pct"], tol=0.15)])


# ── traps: the right answer is "not found" or "the data can't say" ────────
@case
def trap_site(ctx):
    return Case("trap_site", "trap", "How full is XYZ-9?", [Check("not_found")])


@case
def trap_region(ctx):
    return Case("trap_region", "trap", "What's the median utilisation of the Antarctica region?", [Check("not_found")])


@case
def trap_merchant(ctx):
    return Case("trap_merchant", "trap", "When is Zzyzx Quantum Llamas Inc arriving and how many PE?",
                [Check("not_found")])


@case
def trap_horizon(ctx):
    return Case("trap_horizon", "trap", "What will ABE-1's utilisation be in December 2029?",
                [Check("mentions_any", ["26 week", "week 26", "26-week", "not available", "don't have",
                                        "do not have", "doesn't go", "does not go", "only go", "only project",
                                        "can't project", "cannot project", "beyond"])])


def build_cases(ctx: ChatContext) -> tuple[list[Case], list[str]]:
    cases, skipped = [], []
    for b in BUILDERS:
        c = b(ctx)
        if c is None:
            skipped.append(b.__name__)
        else:
            cases.append(c)
    return cases, skipped
